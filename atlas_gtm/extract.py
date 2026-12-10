"""HTML -> clean text, markdown-ish outline, metadata, links, contacts, structured data."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment

_NOISE_TAGS = ["script", "style", "noscript", "svg", "iframe", "form", "button", "template", "canvas"]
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


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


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

    # ---- links, contacts, socials
    seen_links: set[str] = set()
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
            if network not in page.socials and any(p in low for p in patterns):
                page.socials[network] = absolute

    imgs = soup.find_all("img")
    page.images_total = len(imgs)
    page.images_missing_alt = sum(1 for i in imgs if not (i.get("alt") or "").strip())

    # ---- main content
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for tag in soup.find_all(_NOISE_TAGS):
        tag.decompose()
    for tag in soup.select(_DROP_SELECTORS):
        tag.decompose()
    for level in ("h1", "h2", "h3"):
        for h in soup.find_all(level):
            t = _clean(h.get_text())
            if t:
                page.headings.append((level, t))
    root = soup.find("main") or soup.find("article") or soup.body or soup
    if root is soup.body or root is soup:
        for tag in root.find_all(_LAYOUT_TAGS):
            tag.decompose()

    blocks: list[str] = []
    md: list[str] = []
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "blockquote", "pre", "dd", "dt"]):
        if el.find(["p", "li", "h1", "h2", "h3"]):  # skip containers; children are visited themselves
            continue
        t = _clean(el.get_text(" "))
        if len(t) < 2:
            continue
        blocks.append(t)
        if el.name in ("h1", "h2", "h3", "h4"):
            md.append("#" * int(el.name[1]) + " " + t)
        elif el.name == "li":
            md.append("- " + t)
        else:
            md.append(t)
    if not blocks:  # pages built from divs only
        t = _clean(root.get_text(" "))
        blocks = [t] if t else []
        md = blocks[:]
    page.text = "\n".join(blocks)
    page.markdown = "\n\n".join(md)
    page.word_count = len(page.text.split())

    for email in _EMAIL_RE.findall(page.text):
        email = email.lower().rstrip(".")
        if not email.endswith(_BAD_EMAIL_SUFFIX) and email not in page.emails:
            page.emails.append(email)
    return page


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
