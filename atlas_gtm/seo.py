"""Marketing / SEO tools with zero LLM tokens: on-page audit, competitor content gap, SERP snapshot,
and page-change monitoring (e.g. watch a competitor's pricing page)."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import get_settings
from .extract import parse_html
from .http import fetcher
from .rank import STOPWORDS, top_bigrams, top_terms
from .search import search
from .store import slugify


def _syllables(word: str) -> int:
    groups = re.findall(r"[aeiouy]+", word.lower())
    n = len(groups) - (1 if word.lower().endswith("e") and len(groups) > 1 else 0)
    return max(1, n)


def flesch_reading_ease(text: str) -> float | None:
    # a line without a full stop (heading, table cell, bullet) still ends a sentence
    sentences = sum(max(1, len(re.findall(r"[.!?]+(?=\s|$)", ln))) for ln in text.splitlines() if ln.strip()) or 1
    words = re.findall(r"[A-Za-z]+", text)
    if len(words) < 30:
        return None
    syl = sum(_syllables(w) for w in words)
    return round(206.835 - 1.015 * (len(words) / sentences) - 84.6 * (syl / len(words)), 1)


def seo_audit(url: str, keyword: str | None = None) -> dict:
    resp = fetcher().get(url)
    if not resp.ok:
        return {"url": url, "ok": False, "error": resp.error}
    page = parse_html(resp.text, resp.url)
    issues: list[dict] = []

    def issue(sev: str, msg: str, fix: str) -> None:
        issues.append({"severity": sev, "issue": msg, "fix": fix})

    tl, dl = len(page.title), len(page.description)
    if not page.title:
        issue("high", "missing <title>", "add a unique 30-60 character title with the primary keyword")
    elif not 30 <= tl <= 65:
        issue("medium", f"title length {tl} chars", "aim for 30-60 characters")
    if not page.description:
        issue("high", "missing meta description", "write a 70-160 character description with a clear benefit")
    elif not 70 <= dl <= 165:
        issue("low", f"meta description length {dl} chars", "aim for 70-160 characters")
    h1s = [h for lvl, h in page.headings if lvl == "h1"]
    if len(h1s) != 1:
        issue("medium", f"{len(h1s)} <h1> tags", "use exactly one descriptive H1")
    if not page.canonical:
        issue("low", "no canonical link", "add <link rel=canonical> to avoid duplicate-content splits")
    if "noindex" in page.robots_meta.lower():
        issue("high", "page is noindex", "remove noindex if this page should rank")
    if not page.lang:
        issue("low", "no <html lang>", "declare the page language")
    if "og:title" not in page.og or "og:image" not in page.og:
        issue("low", "incomplete Open Graph tags", "add og:title, og:description, og:image for social sharing")
    if not page.json_ld:
        issue("low", "no structured data", "add schema.org JSON-LD (Organization, Product, Article, FAQPage...)")
    if page.word_count < 300:
        issue("medium", f"thin content ({page.word_count} words)", "expand with useful, specific content")
    if page.images_total and page.images_missing_alt / page.images_total > 0.2:
        issue("low", f"{page.images_missing_alt}/{page.images_total} images missing alt text", "add descriptive alt text")

    kw = None
    if keyword:
        k = keyword.lower()
        first100 = " ".join(page.text.split()[:100]).lower()
        count = len(re.findall(re.escape(k), page.text.lower()))
        density = round(100 * count * len(k.split()) / max(1, page.word_count), 2)
        kw = {
            "in_title": k in page.title.lower(),
            "in_h1": any(k in h.lower() for h in h1s),
            "in_description": k in page.description.lower(),
            "in_first_100_words": k in first100,
            "in_url": slugify(k) in resp.url.lower() or k.replace(" ", "-") in resp.url.lower(),
            "occurrences": count,
            "density_pct": density,
        }
        for field, sev in (("in_title", "high"), ("in_h1", "medium"), ("in_first_100_words", "low")):
            if not kw[field]:
                issue(sev, f"keyword not {field.replace('_', ' ')}", f"use '{keyword}' naturally {field.replace('in_', 'in the ').replace('_', ' ')}")
        if density > 3 and count >= 4:  # one mention on a short page is not stuffing
            issue("medium", f"keyword density {density}%", "reduce repetition; write for readers")

    penalty = {"high": 15, "medium": 8, "low": 3}
    score = max(0, 100 - sum(penalty[i["severity"]] for i in issues))
    internal, external = page.internal_links(), page.external_links()
    return {
        "url": resp.url,
        "ok": True,
        "score": score,
        "title": page.title,
        "description": page.description,
        "word_count": page.word_count,
        "reading_ease": flesch_reading_ease(page.text),
        "headings": [f"{lvl}: {h}" for lvl, h in page.headings[:25]],
        "links": {"internal": len(internal), "external": len(external)},
        "structured_data_types": sorted({str(i.get("@type")) for i in page.json_ld}),
        "keyword": kw,
        "top_terms": top_terms(page.text, 15),
        "top_bigrams": top_bigrams(page.text, 10),
        "issues": sorted(issues, key=lambda i: ["high", "medium", "low"].index(i["severity"])),
    }


def content_gap(target_url: str, competitor_urls: list[str], min_share: float = 0.5) -> dict:
    """Terms/topics most competitors cover that the target page doesn't."""
    urls = [target_url, *competitor_urls]
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda u: fetcher().get(u), urls))
    docs, failed = {}, []
    for u, r in zip(urls, responses):
        if r.ok:
            docs[u] = parse_html(r.text, r.url)
        else:
            failed.append({"url": u, "error": r.error})
    if target_url not in docs:
        return {"ok": False, "error": f"could not fetch target: {failed}"}
    target = docs.pop(target_url)
    target_terms = {w for w, _ in top_terms(target.text, 400)} | {b for b, _ in top_bigrams(target.text, 300)}
    term_docs: Counter[str] = Counter()
    for p in docs.values():
        terms = {w for w, _ in top_terms(p.text, 120)} | {b for b, _ in top_bigrams(p.text, 80)}
        term_docs.update(terms)
    need = max(1, round(min_share * len(docs)))
    gaps = [(t, n) for t, n in term_docs.most_common() if n >= need and t not in target_terms and t not in STOPWORDS]
    return {
        "ok": True,
        "target": {"url": target.url, "word_count": target.word_count, "h2s": [h for lvl, h in target.headings if lvl == "h2"][:15]},
        "competitors": [{"url": p.url, "word_count": p.word_count, "h2s": [h for lvl, h in p.headings if lvl == "h2"][:15]}
                        for p in docs.values()],
        "gap_terms": [{"term": t, "competitors_using": n} for t, n in gaps[:40]],
        "failed": failed,
    }


def serp_snapshot(query: str, limit: int = 10) -> dict:
    """What currently ranks for a query (needs a configured web search provider)."""
    sr = search(query, ["web"], limit=limit)
    if not sr["results"] and sr["errors"]:
        return {"ok": False, "error": next(iter(sr["errors"].values())), "query": query}
    titles = " ".join(r["title"] for r in sr["results"])
    return {
        "query": query,
        "results": [{"rank": i + 1, "title": r["title"], "url": r["url"], "snippet": r.get("snippet", "")[:200]}
                    for i, r in enumerate(sr["results"])],
        "common_title_terms": top_terms(titles, 12),
        "errors": sr["errors"],
    }


def watch_page(url: str, max_changes: int = 40) -> dict:
    """Snapshot a page's text and diff it against the previous snapshot (e.g. competitor pricing)."""
    resp = fetcher().get(url, use_cache=False)
    if not resp.ok:
        return {"url": url, "ok": False, "error": resp.error}
    page = parse_html(resp.text, resp.url)
    folder = Path(get_settings().workspace) / "monitor"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{slugify(url, 80)}-{hashlib.sha1(url.encode()).hexdigest()[:8]}.json"
    lines = [ln for ln in page.text.splitlines() if ln.strip()]
    digest = hashlib.sha256("\n".join(lines).encode()).hexdigest()
    previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    path.write_text(json.dumps({"url": resp.url, "at": time.time(), "hash": digest, "lines": lines}), encoding="utf-8")
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(previous["at"])) if previous else None
    if previous is None:
        return {"url": resp.url, "ok": True, "status": "first snapshot saved", "changed": None, "lines": len(lines)}
    if previous["hash"] == digest:
        return {"url": resp.url, "ok": True, "changed": False, "previous_at": since}
    added, removed = [], []
    for ln in difflib.unified_diff(previous["lines"], lines, lineterm="", n=0):
        if ln.startswith("+") and not ln.startswith("+++"):
            added.append(ln[1:])
        elif ln.startswith("-") and not ln.startswith("---"):
            removed.append(ln[1:])
    return {"url": resp.url, "ok": True, "changed": True, "previous_at": since,
            "added": added[:max_changes], "removed": removed[:max_changes]}
