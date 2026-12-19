"""HTML -> clean text, markdown-ish outline, metadata, links, contacts, structured data."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString

_NOISE_TAGS = ["script", "style", "noscript", "svg", "iframe", "form", "button", "template", "canvas", "select",
               "dialog"]
_HIDDEN = '[hidden], [aria-hidden="true"], [style*="display:none"], [style*="display: none"]'
_LAYOUT_TAGS = ["nav", "footer", "header", "aside"]
# Reference lists, citation markers and wiki chrome: never quotable evidence.
_DROP_SELECTORS = ("sup.reference, .mw-editsection, .reflist, .mw-references-wrap, ol.references, .references, "
                   ".navbox, .vertical-navbox, #toc, .toc, .mw-jump-link, .catlinks, [role=navigation]")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
_BAD_EMAIL_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
_SOCIAL = {
    "linkedin": ("linkedin.com/company", "linkedin.com/in", "linkedin.com/school"),
    "twitter": ("twitter.com/", "x.com/"),
    "github": ("github.com/",),
    "youtube": ("youtube.com/",),
    "facebook": ("facebook.com/",),
    "instagram": ("instagram.com/",),
    "crunchbase": ("crunchbase.com/organization",),
    "tiktok": ("tiktok.com/@",),
}


_NOT_A_PROFILE = re.compile(r"/(share|sharer|intent|watch|playlist|issues|pull|blob|tree|releases|status|hashtag|"
                            r"search|login|signup|embed|p)(/|\?|$)|[?&](text|url|u)=")


@dataclass
class Page:
    url: str
    title: str = ""
    description: str = ""
    site_name: str = ""
    lang: str = ""
    canonical: str = ""
    robots_meta: str = ""
    generator: str = ""
    headings: list[tuple[str, str]] = field(default_factory=list)  # (h1|h2|h3, text)
    text: str = ""
    markdown: str = ""
    word_count: int = 0
    links: list[tuple[str, str]] = field(default_factory=list)  # (absolute url, anchor text)
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    socials: dict[str, str] = field(default_factory=dict)
    json_ld: list[dict] = field(default_factory=list)
    og: dict[str, str] = field(default_factory=dict)
    published: str = ""  # publication date as YYYY-MM-DD when the page states one
    images_total: int = 0
    images_missing_alt: int = 0
    raw_html: str = ""

    def internal_links(self) -> list[tuple[str, str]]:
        host = _host(self.url)
        return [(u, t) for u, t in self.links if _host(u) == host]

    def external_links(self) -> list[tuple[str, str]]:
        host = _host(self.url)
        return [(u, t) for u, t in self.links if _host(u) and _host(u) != host]


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower().removeprefix("www.")


# <meta> names that carry the publication date, most trustworthy first in the page's own order.
_DATE_META = {"article:published_time", "og:published_time", "datepublished", "date", "pubdate", "publishdate",
              "publish-date", "dc.date", "dc.date.issued", "dcterms.created", "citation_publication_date",
              "citation_online_date", "parsely-pub-date", "sailthru.date"}


def _date(value) -> str:
    """'2026-03-04T10:00:00Z', '2026/03/04' or '2026-03' -> '2026-03-04' / '2026-03'; anything else -> ''."""
    m = re.match(r"\s*((?:19|20)\d\d)[-/](\d{1,2})(?:[-/](\d{1,2}))?", str(value or ""))
    if not m or not 1 <= int(m.group(2)) <= 12:
        return ""
    return f"{m.group(1)}-{int(m.group(2)):02d}" + (f"-{int(m.group(3)):02d}" if m.group(3) else "")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


# Tags that end a run of text. Everything else (a, b, span, code ...) is inline: its text joins its
# neighbours with no space added, so "<a>client</a>, has" stays "client, has" and quotes stay verbatim.
_BREAKS = {"hr", "p", "div", "li", "ul", "ol", "tr", "td", "th", "table", "dd", "dt", "dl", "section", "article",
           "blockquote", "pre", "figure", "figcaption", "h1", "h2", "h3", "h4", "h5", "h6", "main", "aside",
           "nav", "header", "footer", "details", "summary", "address", "caption"}


# Two inline elements with nothing between them (<a>Pricing</a><a>Docs</a>) are separate items and get a
# space, unless punctuation shows they belong together: "$" + "49", "49" + "/mo", "Node.js" + "®".
_HUGS_LEFT = set(".,;:!?%)]}/'’”®™©-–—")
_HUGS_RIGHT = set("([{“‘$#@/-–—\"'")
_CODE_TAGS = {"pre", "code", "kbd", "samp"}  # highlighters emit one element per token: never add spaces


def _runs(root) -> list[tuple[str, str]]:
    """The text of `root` as (enclosing block tag, text) runs, split wherever a block element starts or
    ends. Text sitting directly in a <div> is kept, which a list of "content" tags would miss."""
    out: list[tuple[str, str]] = []
    cur: list[str] = []
    owner = ""  # block tag that was open when the current run started
    blocks = [root.name or ""]
    glue = False  # one inline element just closed and the next opened with nothing in between
    in_code = 1 if root.name in _CODE_TAGS else 0

    def flush() -> None:
        text = _clean("".join(cur))
        cur.clear()
        if len(text) >= 2:
            out.append((owner, text))

    stack = [(root, iter(root.children))]
    inline_closed = False
    while stack:
        node, children = stack[-1]
        child = next(children, None)
        if child is None:
            stack.pop()
            if node is root:
                break
            in_code -= node.name in _CODE_TAGS
            if node.name in _BREAKS:
                flush()
                blocks.pop()
                inline_closed = False
            else:
                inline_closed = True
            continue
        if isinstance(child, NavigableString):
            text = str(child)
            if not text:
                continue
            if not cur:
                owner = blocks[-1]
            if glue and cur and not in_code:
                left, right = cur[-1][-1:], text[:1]
                if not (left.isspace() or right.isspace() or left in _HUGS_RIGHT or right in _HUGS_LEFT):
                    cur.append(" ")
            cur.append(text)
            glue = inline_closed = False
            continue
        if child.name == "br":
            cur.append(" ")
            continue
        if child.name in _BREAKS:
            flush()
            blocks.append(child.name)
            glue = inline_closed = False
        elif inline_closed:
            glue = True
        in_code += child.name in _CODE_TAGS
        stack.append((child, iter(child.children)))
    flush()
    return out


def _text_of(el) -> str:
    return " ".join(text for _, text in _runs(el))


def parse_html(html: str, url: str, keep_raw: bool = False) -> Page:
    soup = BeautifulSoup(html, "html.parser")
    page = Page(url=url, raw_html=html if keep_raw else "")

    # ---- metadata (before we strip anything)
    page.title = _clean(soup.title.get_text()) if soup.title else ""
    html_tag = soup.find("html")
    page.lang = (html_tag.get("lang") or "") if html_tag else ""
    for meta in soup.find_all("meta"):
        name = (meta.get("name") or meta.get("property") or "").lower()
        content = _clean(meta.get("content") or "")
        if not name or not content:
            continue
        if name == "description":
            page.description = content
        elif name == "robots":
            page.robots_meta = content
        elif name == "generator":
            page.generator = content
        elif name.startswith("og:") or name.startswith("twitter:"):
            page.og[name] = content
        elif name in _DATE_META and not page.published:
            page.published = _date(content)
    page.site_name = page.og.get("og:site_name", "")
    if not page.description:
        page.description = page.og.get("og:description", "")
    canon = soup.find("link", rel=lambda v: v and "canonical" in v)
    page.canonical = canon.get("href", "") if canon else ""

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        page.json_ld.extend(i for i in items if isinstance(i, dict))
    if not page.published:
        page.published = next((d for i in page.json_ld if (d := _date(i.get("datePublished")))), "")

    # ---- links, contacts, socials
    seen_links: set[str] = set()
    social_depth: dict[str, int] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith("mailto:"):
            email = href[7:].split("?")[0].strip().lower()
            if email and email not in page.emails:
                page.emails.append(email)
            continue
        if href.startswith("tel:"):
            phone = _clean(href[4:])
            if phone and phone not in page.phones:
                page.phones.append(phone)
            continue
        if href.startswith(("#", "javascript:")):
            continue
        absolute = urljoin(url, href).split("#")[0]
        if absolute in seen_links:
            continue
        seen_links.add(absolute)
        page.links.append((absolute, _clean(a.get_text())[:120]))
        low = absolute.lower()
        for network, patterns in _SOCIAL.items():
            if any(p in low for p in patterns) and not _NOT_A_PROFILE.search(low):
                # share buttons, videos and issue links are not the company's profile; of the rest keep
                # the shortest path
                depth = urlsplit(absolute).path.strip("/").count("/")
                if network not in social_depth or depth < social_depth[network]:
                    social_depth[network] = depth
                    page.socials[network] = absolute

    imgs = soup.find_all("img")
    page.images_total = len(imgs)
    page.images_missing_alt = sum(1 for i in imgs if not (i.get("alt") or "").strip())

    # ---- main content
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for tag in soup.select("pre button, code button"):
        tag.unwrap()  # docs sites wrap code identifiers in hover buttons; the text is part of the sample
    for tag in soup.find_all(_NOISE_TAGS):
        tag.decompose()
    for tag in soup.select(_DROP_SELECTORS):
        tag.decompose()
    for tag in soup.select(_HIDDEN):
        tag.decompose()
    for level in ("h1", "h2", "h3"):
        for h in soup.find_all(level):
            t = _text_of(h)
            if t:
                page.headings.append((level, t))
    root = soup.find("main") or soup.find("article") or soup.body or soup
    if root is soup.body or root is soup:
        for tag in root.find_all(_LAYOUT_TAGS):
            tag.decompose()

    blocks: list[str] = []
    md: list[str] = []
    for tag, t in _runs(root):
        blocks.append(t)
        if tag in ("h1", "h2", "h3", "h4"):
            md.append("#" * int(tag[1]) + " " + t)
        elif tag == "li":
            md.append("- " + t)
        else:
            md.append(t)
    page.text = "\n".join(blocks)
    page.markdown = "\n\n".join(md)
    page.word_count = len(page.text.split())

    for email in _EMAIL_RE.findall(page.text):
        email = email.lower().rstrip(".")
        if not email.endswith(_BAD_EMAIL_SUFFIX) and email not in page.emails:
            page.emails.append(email)
    return page


_BINARY_TYPES = ("image/", "audio/", "video/", "font/", "application/zip", "application/gzip", "application/octet-stream")


def page_from_response(resp) -> tuple[Page | None, str | None]:
    """Turn a fetched response into a readable Page: HTML is parsed, PDFs (already extracted by the
    fetcher) and plain text or JSON are kept as text. Returns (None, reason) when there is nothing to read."""
    ctype = (resp.content_type or "").split(";")[0].strip().lower()
    text = resp.text or ""
    if ctype == "application/pdf":
        title = (resp.meta or {}).get("title") or ""
        return Page(url=resp.url, title=title, text=text, markdown=text.replace("\n", "\n\n"),
                    word_count=len(text.split())), None
    head = text.lstrip()[:300].lower()
    if "html" in ctype or "xml" in ctype or head.startswith(("<!doctype", "<html", "<?xml")) or "<body" in head:
        return parse_html(text, resp.url), None
    if ctype.startswith(_BINARY_TYPES) or text.count("\ufffd") > max(3, len(text) // 50):
        return None, f"not a readable page (content-type {ctype or 'unknown'})"
    text = text.strip()
    if not text:
        return None, "the response was empty"
    return Page(url=resp.url, text=text, markdown=text, word_count=len(text.split())), None


def organization_facts(page: Page) -> dict:
    """Pull company facts from schema.org JSON-LD (Organization / Corporation / LocalBusiness)."""
    facts: dict = {}
    for item in page.json_ld:
        types = item.get("@type")
        types = types if isinstance(types, list) else [types]
        if not any(t in {"Organization", "Corporation", "LocalBusiness", "SoftwareApplication", "OnlineBusiness"}
                   for t in types if isinstance(t, str)):
            continue
        for key in ("name", "legalName", "foundingDate", "numberOfEmployees", "email", "telephone",
                    "description", "url", "logo", "sameAs", "address", "founder", "areaServed"):
            if key in item and key not in facts:
                value = item[key]
                if isinstance(value, dict):
                    value = value.get("value") or value.get("name") or {
                        k: v for k, v in value.items() if not k.startswith("@")
                    }
                facts[key] = value
    return facts


def truncate(text: str, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    return cut[: cut.rfind(" ")] + " …[truncated]" if " " in cut else cut
