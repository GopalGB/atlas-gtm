"""Multi-source search with zero LLM tokens.

Keyless sources work out of the box: news (Google News RSS), hackernews, github, openalex,
crossref, arxiv, wikipedia, sec (EDGAR full-text; needs ATLAS_SEC_CONTACT).
General web search ("web") uses whichever you configure: SearXNG (free, self-hosted; see
docker-compose.yml), Brave, Tavily or Serper. If none is configured, agents should pass URLs
they found with their own search tool to `research_gather` / `fetch_page`.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from urllib.parse import quote

from ..config import Settings, get_settings
from ..http import Fetcher, fetcher


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    source: str = ""
    published: str | None = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        if not d["extra"]:
            d.pop("extra")
        return d


class ProviderError(RuntimeError):
    pass


def _strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def _json(resp) -> dict:
    if not resp.ok:
        raise ProviderError(resp.error or f"HTTP {resp.status}")
    try:
        return resp.json()
    except ValueError as e:
        raise ProviderError(f"invalid JSON: {e}") from e


# ---------------------------------------------------------------------- general web (configured)
def _searxng(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    if not s.searxng_url:
        raise ProviderError("SEARXNG_URL not set")
    data = _json(f.get(s.searxng_url.rstrip("/") + "/search", params={"q": q, "format": "json"}, check_robots=False))
    if not data.get("results") and data.get("unresponsive_engines"):
        # Every engine failed: say so, or "no results" would look like an empty market.
        engines = ", ".join(f"{e[0]} ({e[1]})" if isinstance(e, list | tuple) and len(e) > 1 else str(e)
                            for e in data["unresponsive_engines"])
        raise ProviderError(f"SearXNG engines unavailable: {engines}")
    return [
        SearchResult(r.get("title", ""), r.get("url", ""), r.get("content", ""), "searxng", r.get("publishedDate"))
        for r in data.get("results", [])[:limit]
    ]


def _brave(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    if not s.brave_api_key:
        raise ProviderError("BRAVE_API_KEY not set")
    data = _json(f.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": q, "count": min(limit, 20), "text_decorations": "false"},
        headers={"X-Subscription-Token": s.brave_api_key, "Accept": "application/json"},
        check_robots=False,
    ))
    # page_age is the published/modified date; age is display text such as "2 days ago".
    return [
        SearchResult(r.get("title", ""), r.get("url", ""), _strip_tags(r.get("description", "")), "brave",
                     r.get("page_age") or r.get("age"))
        for r in data.get("web", {}).get("results", [])[:limit]
    ]


def _tavily(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    if not s.tavily_api_key:
        raise ProviderError("TAVILY_API_KEY not set")
    data = _json(f.post_json(
        "https://api.tavily.com/search",
        {"query": q, "max_results": min(limit, 20), "include_published_date": True},
        headers={"Authorization": f"Bearer {s.tavily_api_key}"},
    ))
    return [
        SearchResult(r.get("title", ""), r.get("url", ""), r.get("content", ""), "tavily", r.get("published_date"))
        for r in data.get("results", [])[:limit]
    ]


def _serper(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    if not s.serper_api_key:
        raise ProviderError("SERPER_API_KEY not set")
    data = _json(f.post_json(
        "https://google.serper.dev/search", {"q": q, "num": min(limit, 20)}, headers={"X-API-KEY": s.serper_api_key}
    ))
    return [
        SearchResult(r.get("title", ""), r.get("link", ""), r.get("snippet", ""), "serper", r.get("date"))
        for r in data.get("organic", [])[:limit]
    ]


# ---------------------------------------------------------------------- keyless sources
def _news(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    """Google News RSS, falling back to GDELT when Google is unavailable or blocks the network."""
    try:
        return _google_news(q, limit, f)
    except ProviderError as google_err:
        try:
            return _gdelt(q, limit, f, s)
        except ProviderError as gdelt_err:
            raise ProviderError(f"google news: {google_err}; gdelt fallback: {gdelt_err}") from None


def _google_news(q: str, limit: int, f: Fetcher) -> list[SearchResult]:
    resp = f.get(
        "https://news.google.com/rss/search",
        params={"q": q, "hl": "en-US", "gl": "US", "ceid": "US:en"},
        check_robots=False,
    )
    if not resp.ok:
        if "automated queries" in resp.text:
            raise ProviderError("Google blocked this network as automated traffic")
        raise ProviderError(resp.error or "news feed unavailable")
    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError as e:
        raise ProviderError(f"unreadable news feed: {e}") from None
    out = []
    for item in root.iter("item"):
        source_el = item.find("source")
        out.append(SearchResult(
            title=item.findtext("title", ""),
            url=item.findtext("link", ""),
            snippet=_strip_tags(item.findtext("description", ""))[:300],
            source="news",
            published=item.findtext("pubDate"),
            extra={"publisher": source_el.text if source_el is not None else None,
                   "publisher_url": source_el.get("url") if source_el is not None else None},
        ))
        if len(out) >= limit:
            break
    return out


def _gdelt(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    """GDELT DOC 2.0: free global news index with direct article URLs (asks for <= 1 request / 5 s)."""
    resp = f.get(
        "https://api.gdeltproject.org/api/v2/doc/doc",
        params={"query": q, "mode": "artlist", "format": "json", "maxrecords": max(1, min(limit, 75)),
                "sort": "hybridrel"},
        check_robots=False,
    )
    if not resp.ok:
        raise ProviderError(resp.error or "gdelt unavailable")
    try:
        data = json.loads(resp.text)
    except json.JSONDecodeError:
        # GDELT answers query problems (e.g. "phrase too short") in plain text with HTTP 200
        raise ProviderError(re.sub(r"\s+", " ", resp.text).strip()[:200] or "empty gdelt response") from None
    out = []
    for a in (data.get("articles") or [])[:limit]:
        seen = a.get("seendate") or ""
        published = (f"{seen[0:4]}-{seen[4:6]}-{seen[6:8]}T{seen[9:11]}:{seen[11:13]}:{seen[13:15]}Z"
                     if re.fullmatch(r"\d{8}T\d{6}Z", seen) else seen or None)
        out.append(SearchResult(
            # GDELT tokenizes titles ("In - Store , With"); undo the spacing around punctuation
            title=re.sub(r"(\w) - (\w)", r"\1-\2", re.sub(r"\s+([,.;:!?%)])", r"\1", a.get("title", ""))),
            url=a.get("url", ""),
            snippet="",
            source="gdelt",
            published=published,
            extra={"publisher": a.get("domain"), "language": a.get("language"), "country": a.get("sourcecountry")},
        ))
    return out


def _hackernews_recent(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    """Hacker News stories, newest first (for trigger events rather than all-time relevance)."""
    return _hackernews(q, limit, f, s, endpoint="search_by_date", tags="story", title_only=True)


def _hackernews(q: str, limit: int, f: Fetcher, s: Settings, endpoint: str = "search",
                tags: str | None = None, title_only: bool = False) -> list[SearchResult]:
    params = {"query": q, "hitsPerPage": limit, **({"tags": tags} if tags else {}),
              **({"restrictSearchableAttributes": "title"} if title_only else {})}
    data = _json(f.get(f"https://hn.algolia.com/api/v1/{endpoint}", params=params, check_robots=False))
    out = []
    for h in data.get("hits", [])[:limit]:
        discussion = f"https://news.ycombinator.com/item?id={h.get('objectID')}"
        out.append(SearchResult(
            title=h.get("title") or h.get("story_title") or "",
            url=h.get("url") or discussion,
            snippet=_strip_tags(h.get("story_text") or h.get("comment_text") or "")[:300],
            source="hackernews",
            published=h.get("created_at"),
            extra={"points": h.get("points"), "comments": h.get("num_comments"), "discussion": discussion},
        ))
    return out


def _github(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    headers = {"Accept": "application/vnd.github+json"}
    if s.github_token:
        headers["Authorization"] = f"Bearer {s.github_token}"
    data = _json(f.get(
        "https://api.github.com/search/repositories",
        params={"q": q, "per_page": limit, "sort": "stars"},
        headers=headers,
        check_robots=False,
    ))
    return [
        SearchResult(
            title=r.get("full_name", ""),
            url=r.get("html_url", ""),
            snippet=r.get("description") or "",
            source="github",
            published=r.get("pushed_at"),
            extra={"stars": r.get("stargazers_count"), "language": r.get("language"), "owner": (r.get("owner") or {}).get("login"),
                   "homepage": r.get("homepage") or None},
        )
        for r in data.get("items", [])[:limit]
    ]


def _openalex_abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    positions = [(pos, word) for word, idxs in inv.items() for pos in idxs]
    return " ".join(w for _, w in sorted(positions))


def _openalex(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    data = _json(f.get("https://api.openalex.org/works", params={"search": q, "per-page": limit}, check_robots=False))
    out = []
    for w in data.get("results", [])[:limit]:
        loc = w.get("primary_location") or {}
        url = w.get("doi") or loc.get("landing_page_url") or w.get("id", "")
        out.append(SearchResult(
            title=w.get("display_name") or "",
            url=url,
            snippet=_openalex_abstract(w.get("abstract_inverted_index"))[:600],
            source="openalex",
            published=str(w.get("publication_year") or ""),
            extra={"cited_by": w.get("cited_by_count"), "venue": (loc.get("source") or {}).get("display_name")},
        ))
    return out


def _crossref(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    data = _json(f.get("https://api.crossref.org/works", params={"query": q, "rows": limit}, check_robots=False))
    out = []
    for it in data.get("message", {}).get("items", [])[:limit]:
        parts = (it.get("issued") or {}).get("date-parts") or [[None]]
        out.append(SearchResult(
            title=(it.get("title") or [""])[0],
            url=it.get("URL", ""),
            snippet=_strip_tags(it.get("abstract", ""))[:600],
            source="crossref",
            published="-".join(str(p) for p in parts[0] if p),
            extra={"venue": (it.get("container-title") or [None])[0], "cited_by": it.get("is-referenced-by-count")},
        ))
    return out


_ATOM = "{http://www.w3.org/2005/Atom}"


def _arxiv_query(q: str) -> str:
    """arXiv treats `all:a b c` loosely; require every meaningful term (quoted phrases kept)."""
    from ..rank import STOPWORDS

    parts = re.findall(r'"[^"]+"|[\w-]+', q)
    terms = [p for p in parts if p.startswith('"') or (p.lower() not in STOPWORDS and len(p) > 1)][:6]
    return " AND ".join(f"all:{t}" for t in terms) if terms else f"all:{q}"


def _arxiv(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    resp = f.get("https://export.arxiv.org/api/query",
                 params={"search_query": _arxiv_query(q), "max_results": limit, "sortBy": "relevance"},
                 check_robots=False)
    if not resp.ok:
        raise ProviderError(resp.error or "arxiv unavailable")
    root = ET.fromstring(resp.text)
    return [
        SearchResult(
            title=re.sub(r"\s+", " ", e.findtext(f"{_ATOM}title", "")).strip(),
            url=e.findtext(f"{_ATOM}id", ""),
            snippet=re.sub(r"\s+", " ", e.findtext(f"{_ATOM}summary", "")).strip()[:600],
            source="arxiv",
            published=e.findtext(f"{_ATOM}published"),
            extra={"authors": [a.findtext(f"{_ATOM}name") for a in e.findall(f"{_ATOM}author")][:6]},
        )
        for e in root.findall(f"{_ATOM}entry")
    ]


def _wikipedia(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    data = _json(f.get(
        "https://en.wikipedia.org/w/api.php",
        params={"action": "query", "list": "search", "srsearch": q, "format": "json", "srlimit": limit},
        check_robots=False,
    ))
    return [
        SearchResult(
            title=r.get("title", ""),
            url="https://en.wikipedia.org/wiki/" + quote(r.get("title", "").replace(" ", "_")),
            snippet=_strip_tags(r.get("snippet", "")),
            source="wikipedia",
            published=r.get("timestamp"),
        )
        for r in data.get("query", {}).get("search", [])[:limit]
    ]


def _sec(q: str, limit: int, f: Fetcher, s: Settings) -> list[SearchResult]:
    if not s.sec_contact:
        raise ProviderError("set ATLAS_SEC_CONTACT (e.g. 'YourCo ops@yourco.com'); SEC asks automated clients to identify themselves")
    data = _json(f.get(
        "https://efts.sec.gov/LATEST/search-index",
        params={"q": f'"{q}"' if " " in q and '"' not in q else q},
        headers={"User-Agent": f"AtlasGTM/0.1 {s.sec_contact}"},
        check_robots=False,
    ))
    out = []
    for hit in data.get("hits", {}).get("hits", [])[:limit]:
        src = hit.get("_source", {})
        adsh = src.get("adsh", "")
        filename = hit.get("_id", ":").split(":", 1)[-1]
        ciks = src.get("ciks") or ["0"]
        url = f"https://www.sec.gov/Archives/edgar/data/{int(ciks[0])}/{adsh.replace('-', '')}/{filename}"
        out.append(SearchResult(
            title=f"{(src.get('display_names') or [''])[0]} - {src.get('form', '')}",
            url=url,
            snippet=f"Form {src.get('form')} filed {src.get('file_date')}",
            source="sec",
            published=src.get("file_date"),
            extra={"form": src.get("form"), "company": (src.get("display_names") or [None])[0]},
        ))
    return out


PROVIDERS: dict[str, Callable[[str, int, Fetcher, Settings], list[SearchResult]]] = {
    "searxng": _searxng,
    "brave": _brave,
    "tavily": _tavily,
    "serper": _serper,
    "news": _news,
    "gdelt": _gdelt,
    "hackernews": _hackernews,
    "hackernews_recent": _hackernews_recent,
    "github": _github,
    "openalex": _openalex,
    "crossref": _crossref,
    "arxiv": _arxiv,
    "wikipedia": _wikipedia,
    "sec": _sec,
}
WEB_CHAIN = ["searxng", "brave", "tavily", "serper"]
SOURCE_GROUPS = {
    "web": WEB_CHAIN,
    "academic": ["openalex", "arxiv", "crossref"],
    "market": ["news", "hackernews"],
    "dev": ["github", "hackernews"],
}


def configured_web_provider(s: Settings | None = None) -> str | None:
    s = s or get_settings()
    for name, ok in (("searxng", s.searxng_url), ("brave", s.brave_api_key), ("tavily", s.tavily_api_key),
                     ("serper", s.serper_api_key)):
        if ok:
            return name
    return None


def search(query: str, sources: list[str] | None = None, limit: int = 8,
           settings: Settings | None = None, http: Fetcher | None = None) -> dict:
    """Search several sources in parallel. Returns {results, errors, sources_used}."""
    s = settings or get_settings()
    f = http or fetcher()
    wanted = sources or ["web", "news"]
    names: list[str] = []
    errors: dict[str, str] = {}
    for src in wanted:
        if src == "web":
            provider = configured_web_provider(s)
            if provider:
                names.append(provider)
            else:
                errors["web"] = ("no general web search configured: set SEARXNG_URL (free, see docker-compose.yml), "
                                 "BRAVE_API_KEY, TAVILY_API_KEY or SERPER_API_KEY - or pass URLs from your own search")
        elif src in SOURCE_GROUPS:
            names.extend(SOURCE_GROUPS[src])
        elif src in PROVIDERS:
            names.append(src)
        else:
            errors[src] = f"unknown source; choose from {sorted(set(PROVIDERS) | set(SOURCE_GROUPS))}"
    names = list(dict.fromkeys(names))

    def run(name: str):
        try:
            return name, PROVIDERS[name](query, limit, f, s), None
        except Exception as e:  # providers must never take the whole search down
            return name, [], f"{type(e).__name__}: {e}"

    results: list[SearchResult] = []
    with ThreadPoolExecutor(max_workers=max(1, min(len(names), 6))) as pool:
        for name, res, err in pool.map(run, names):
            if err:
                errors[name] = err
            results.extend(res)
    seen: set[str] = set()
    unique = []
    for r in results:
        key = r.url.rstrip("/").lower()
        if r.url and key not in seen:
            seen.add(key)
            unique.append(r)
    return {"query": query, "sources_used": names, "results": [r.to_dict() for r in unique], "errors": errors}
