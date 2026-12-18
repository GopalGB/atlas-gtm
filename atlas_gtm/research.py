"""Extractive, citation-first research with zero LLM tokens.

The pipeline is deliberately "Harvey-style": nothing enters the evidence ledger unless it
is a *verbatim* sentence from a fetched source, every source gets a credibility tier, and
any draft written on top of the ledger (by your agent, or by Atlas' optional Claude layer)
can be audited sentence-by-sentence against the quotes it cites.

    gather()          search -> fetch -> rank sentences (BM25) -> ledger of quotes [E1..En]
    verify_claims()   lexical support check of claims against the ledger
    check_citations() audit a markdown draft: bad [n] markers, unsupported or uncited claims
    build_report()    clean citations, append bibliography + audit, save to the workspace
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .citations import SourceRegistry, bibliography, validate_report_citations
from .config import get_settings
from .extract import page_from_response
from .http import fetcher
from .rank import coverage, jaccard, numbers_in, rank_passages, split_sentences, tokenize
from .search import search
from .store import slugify

_UNFETCHABLE_HOSTS = {"news.google.com"}  # JS redirect links: keep the snippet, don't fetch


def _ledger_dir() -> Path:
    path = Path(get_settings().workspace) / "ledgers"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Ledger:
    id: str
    question: str
    created_at: float
    registry: SourceRegistry = field(default_factory=SourceRegistry)
    evidence: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)

    @classmethod
    def new(cls, question: str) -> Ledger:
        # random suffix: two gathers for the same question must not share (and overwrite) a ledger
        return cls(id=f"{slugify(question, 40)}-{secrets.token_hex(3)}", question=question, created_at=time.time())

    @classmethod
    def load(cls, ledger_id: str) -> Ledger:
        path = _ledger_dir() / f"{slugify(ledger_id, 80)}.json"
        if not path.is_file():
            raise FileNotFoundError(f"no ledger '{ledger_id}' in {path.parent}")
        d = json.loads(path.read_text(encoding="utf-8"))
        return cls(id=d["id"], question=d["question"], created_at=d["created_at"],
                   registry=SourceRegistry.restore(d["sources"]), evidence=d["evidence"], failed=d.get("failed", []))

    def save(self) -> Path:
        path = _ledger_dir() / f"{slugify(self.id, 80)}.json"
        path.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")
        return path

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "question": self.question,
            "created_at": self.created_at,
            "sources": [s.to_dict() for s in self.registry.all()],
            "evidence": self.evidence,
            "failed": self.failed,
        }


def _fetch_page(url: str):
    resp = fetcher().get(url)
    if not resp.ok:
        return url, None, resp.error
    page, reason = page_from_response(resp)
    return resp.url, page, reason


# The MCP server runs tools in threads, so two gathers can extend the same ledger at once.
_ledger_lock = threading.Lock()


def gather(
    question: str,
    urls: list[str] | None = None,
    sources: list[str] | None = None,
    max_sources: int = 8,
    quotes_per_source: int = 3,
    ledger_id: str | None = None,
    focus_terms: list[str] | None = None,
) -> dict:
    s = get_settings()
    if ledger_id:
        Ledger.load(ledger_id)  # a wrong id should fail before we spend time fetching
    search_errors: dict = {}
    candidates: list[dict] = []
    if urls:
        candidates = [{"url": u, "title": "", "snippet": "", "published": None} for u in dict.fromkeys(urls)]
    else:
        sr = search(question, sources or ["web", "news", "wikipedia"], limit=max(4, max_sources))
        candidates, search_errors = sr["results"], sr["errors"]

    to_fetch = [c for c in candidates if urlsplit(c["url"]).netloc not in _UNFETCHABLE_HOSTS][:max_sources]
    snippet_only = [c for c in candidates if urlsplit(c["url"]).netloc in _UNFETCHABLE_HOSTS][:max_sources]

    with ThreadPoolExecutor(max_workers=s.max_parallel) as pool:
        fetched = list(pool.map(_fetch_page, [c["url"] for c in to_fetch]))

    # Build one corpus of sentences across all pages so IDF is global.
    pages: list[tuple[dict, str, object]] = []  # (candidate, final url, Page)
    sentences: list[tuple[int, str]] = []  # (index into pages, sentence)
    failed_now: list[dict] = []
    for cand, (final_url, page, err) in zip(to_fetch, fetched):
        if page is None:
            failed_now.append({"url": cand["url"], "error": err})
            continue
        headings = {_norm(h) for _, h in page.headings} | {_norm(page.title)}
        sentences.extend((len(pages), sent) for sent in split_sentences(page.text) if not _is_headline(sent, headings))
        pages.append((cand, final_url, page))

    picked: list[tuple[float, int, str]] = []  # (score, index into pages, sentence), best first
    if sentences:
        ranked = rank_passages(question, [sent for _, sent in sentences], k=len(sentences), extra_terms=focus_terms)
        per_page: dict[int, list[list[str]]] = {}
        for score, idx in ranked:
            page_idx, sent = sentences[idx]
            chosen = per_page.setdefault(page_idx, [])
            if len(chosen) >= quotes_per_source:
                continue
            toks = tokenize(sent)
            if any(jaccard(toks, c) > 0.8 for c in chosen):
                continue
            chosen.append(toks)
            picked.append((score, page_idx, sent))

    quoted = {page_idx for _, page_idx, _ in picked}
    no_quotes = [
        {"url": final_url, "reason": "the page has almost no text (rendered by JavaScript, or behind a login?)"
         if page.word_count < 40 else "no sentence matched the question; try focus_terms or a narrower question"}
        for i, (_, final_url, page) in enumerate(pages) if i not in quoted
    ]
    headlines = [c for c in snippet_only if c.get("title") or c.get("snippet")]
    if not picked and not headlines:
        # Nothing to cite. Say why instead of handing back an empty ledger.
        if failed_now or no_quotes:
            why = f"no evidence gathered from {len(to_fetch)} page(s)"
        elif search_errors:
            why = "no evidence gathered: the search returned nothing"
        else:
            why = "no evidence gathered: no pages to read"
        return {"ok": False, "error": why, "failed": failed_now, "no_quotes": no_quotes, "search_errors": search_errors,
                **({"ledger_id": ledger_id} if ledger_id else {})}

    with _ledger_lock:
        return _record(question, ledger_id, pages, picked, headlines, failed_now, no_quotes, search_errors)


def _record(question, ledger_id, pages, picked, headlines, failed_now, no_quotes, search_errors) -> dict:
    """Add the picked quotes to the ledger (creating it if needed) and report what is new."""
    ledger = Ledger.load(ledger_id) if ledger_id else Ledger.new(question)
    # Only pages that gave a quote become sources, numbered in the order the URLs were given.
    source_ids: dict[int, int] = {}
    for page_idx in sorted({page_idx for _, page_idx, _ in picked}):
        cand, final_url, page = pages[page_idx]
        title = page.title or cand.get("title") or final_url
        source_ids[page_idx] = ledger.registry.add(final_url, title, cand.get("published") or page.published or None).id

    new_evidence: list[dict] = []
    next_id = len(ledger.evidence) + 1
    already = {(e["source_id"], e["quote"]) for e in ledger.evidence}
    for score, page_idx, sent in picked:
        if (source_ids[page_idx], sent) in already:  # the same page gathered twice
            continue
        new_evidence.append({"id": f"E{next_id}", "source_id": source_ids[page_idx], "quote": sent,
                             "score": round(score, 2), "kind": "page-quote"})
        next_id += 1

    for c in headlines:
        publisher = (c.get("extra") or {}).get("publisher")
        src = ledger.registry.add(c["url"], f"{c.get('title', '')}" + (f" ({publisher})" if publisher else ""), c.get("published"))
        new_evidence.append({"id": f"E{next_id}", "source_id": src.id, "quote": c.get("title", ""),
                             "score": 0.0, "kind": "headline"})
        next_id += 1

    # Corroboration + numeric conflicts across *different* sources (whole ledger).
    all_ev = ledger.evidence + new_evidence
    toks = {e["id"]: tokenize(e["quote"]) for e in all_ev}
    conflicts = []
    seen_pairs: set[frozenset] = set()
    for e in new_evidence:
        e["corroborated_by"] = sorted({
            o["source_id"] for o in all_ev
            if o["source_id"] != e["source_id"] and jaccard(toks[e["id"]], toks[o["id"]]) >= 0.25
        })
        en = _typed_numbers(e["quote"])
        if not en:
            continue
        for o in all_ev:
            if o["source_id"] == e["source_id"] or o["id"] == e["id"]:
                continue
            on = _typed_numbers(o["quote"])
            shared = set(toks[e["id"]]) & set(toks[o["id"]])
            clash = [k for k in en.keys() & on.keys() if not (en[k] & on[k])]
            pair = frozenset((e["id"], o["id"]))
            if clash and pair not in seen_pairs \
                    and len(shared - {t for t in shared if any(c.isdigit() for c in t)}) >= 3:
                seen_pairs.add(pair)
                # years let the reader tell a real disagreement from forecasts for different periods
                conflicts.append({"a": e["id"], "b": o["id"], "kind": clash[0],
                                  "numbers_a": sorted(en[clash[0]]), "numbers_b": sorted(on[clash[0]]),
                                  "years_a": _years(e["quote"]), "years_b": _years(o["quote"])})
    ledger.evidence.extend(new_evidence)
    ledger.failed.extend(failed_now)
    ledger.save()

    used = {e["source_id"] for e in new_evidence}
    return {
        "ledger_id": ledger.id,
        "question": question,
        "sources": [
            {"id": src.id, "title": src.title, "url": src.url, "tier": src.tier, "credibility": src.credibility,
             "published": src.page_age}
            for src in ledger.registry.all() if src.id in used
        ],
        "evidence": new_evidence,
        "failed": failed_now,
        "no_quotes": no_quotes,
        "search_errors": search_errors,
        "possible_conflicts": conflicts[:10],
        "totals": {"sources": len(ledger.registry), "evidence": len(ledger.evidence)},
        "next": "Write your answer citing sources as [source_id]; then call research_check_citations or research_build_report.",
    }


_CURRENCY_WORDS = re.compile(r"\b(USD|US\$|EUR|GBP|INR|JPY|CNY|Rs\.?|dollars?|euros?|rupees?)\b", re.I)
_SCALE = ("thousand", "million", "billion", "trillion", "crore", "lakh", "k", "m", "bn", "b", "tn")


def _years(text: str) -> list[str]:
    return sorted(set(re.findall(r"\b(?:19|20)\d\d\b", text)))


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", (text or "").lower()).strip()


_SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "vs", "with"}


def _is_headline(sentence: str, headings: set[str]) -> bool:
    """Headings, page titles and Title-Case lines without closing punctuation are labels, not evidence."""
    if _norm(sentence) in headings:
        return True
    if sentence.rstrip().endswith((".", "!", "?", ":", ";", '"', "”")):
        return False
    words = [w for w in re.findall(r"[A-Za-z][\w'&-]*", sentence) if w.lower() not in _SMALL_WORDS]
    return bool(words) and sum(w[0].isupper() for w in words) / len(words) >= 0.6


def _typed_numbers(text: str) -> dict[str, set[str]]:
    """Numbers grouped by kind (percent / money / count), ignoring bare years."""
    out: dict[str, set[str]] = {}
    currency_text = bool(_CURRENCY_WORDS.search(text))
    for n in numbers_in(text):
        if n.endswith(("%", "percent")):
            kind = "percent"
        elif n[0] in "$€£₹" or (currency_text and n.lower().endswith(_SCALE)):
            kind = "money"
        elif re.fullmatch(r"(19|20)\d\d", n):
            continue
        else:
            kind = "count"
        out.setdefault(kind, set()).add(n.replace("percent", "%"))
    return out


# ---------------------------------------------------------------------- verification
def _support(claim: str, candidates: list[dict]) -> dict:
    ct = tokenize(claim)
    cnums = numbers_in(claim)
    best, best_cov, best_nums_ok = None, 0.0, False
    for e in candidates:
        qt = tokenize(e["quote"])
        cov = coverage(ct, qt)
        nums_ok = not cnums or cnums <= numbers_in(e["quote"])
        if (cov + (0.15 if nums_ok and cnums else 0)) > (best_cov + (0.15 if best_nums_ok and cnums else 0)):
            best, best_cov, best_nums_ok = e, cov, nums_ok
    if best is None or best_cov < 0.3:
        verdict = "unsupported"
    elif best_cov >= 0.55 and best_nums_ok:
        verdict = "supported"
    else:
        verdict = "partial"
    out = {"claim": claim, "verdict": verdict, "coverage": round(best_cov, 2)}
    if best is not None:
        out["best_evidence"] = {"id": best["id"], "source_id": best["source_id"], "quote": best["quote"]}
        if cnums and not best_nums_ok:
            out["note"] = f"numbers {sorted(cnums)} not found in the best-matching quote"
    return out


def verify_claims(claims: list[str], ledger_id: str) -> dict:
    ledger = Ledger.load(ledger_id)
    results = [_support(c, ledger.evidence) for c in claims]
    counts: dict[str, int] = {}
    for r in results:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    return {"ledger_id": ledger_id, "summary": counts, "results": results,
            "method": "lexical overlap + number matching against verbatim quotes (no LLM); review 'partial' items"}


_CITE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def _draft_sentences(markdown: str) -> list[str]:
    body = re.split(r"(?im)^#+\s*(sources|references|bibliography)\b", markdown)[0]
    lines = [ln for ln in body.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    text = "\n".join(re.sub(r"^\s*[-*>]\s+|^\s*\d+\.\s+", "", ln) for ln in lines)
    return split_sentences(text, min_len=15, max_len=2000)


def check_citations(markdown: str, ledger_id: str) -> dict:
    ledger = Ledger.load(ledger_id)
    valid = {s.id for s in ledger.registry.all()}
    by_source: dict[int, list[dict]] = {}
    for e in ledger.evidence:
        by_source.setdefault(e["source_id"], []).append(e)

    issues, supported, cited_total = [], 0, 0
    for sent in _draft_sentences(markdown):
        ids = [int(x) for m in _CITE.finditer(sent) for x in re.split(r"\s*,\s*", m.group(1))]
        claim = re.sub(r"\s+([.,;:!?])", r"\1", _CITE.sub("", sent)).strip()
        if not ids:
            if numbers_in(claim) and len(tokenize(claim)) >= 4:
                issues.append({"sentence": claim, "problem": "uncited factual claim (contains figures)"})
            continue
        cited_total += 1
        bad = [i for i in ids if i not in valid]
        if bad:
            issues.append({"sentence": claim, "problem": f"cites unknown source ids {bad}"})
        pool = [e for i in ids if i in valid for e in by_source.get(i, [])]
        if not pool:
            known = [i for i in ids if i in valid]
            if known:  # a real source, but the ledger holds no quote from it to check against
                issues.append({"sentence": claim, "problem": f"cannot be checked: no quotes in the ledger for {known}"})
            continue
        res = _support(claim, pool)
        if res["verdict"] == "supported":
            supported += 1
        else:
            issues.append({"sentence": claim, "problem": f"{res['verdict']} by cited sources", **(
                {"closest_quote": res["best_evidence"]["quote"]} if "best_evidence" in res else {})})
    return {
        "ledger_id": ledger_id,
        "cited_sentences": cited_total,
        "supported": supported,
        "support_rate": round(supported / cited_total, 2) if cited_total else None,
        "issues": issues[:40],
    }


def build_report(title: str, markdown: str, ledger_id: str, save: bool = True) -> dict:
    ledger = Ledger.load(ledger_id)
    valid = {s.id for s in ledger.registry.all()}
    clean, cited, invalid = validate_report_citations(markdown, valid)
    audit = check_citations(clean, ledger_id)
    rate = audit["support_rate"]
    appendix = [
        "",
        "---",
        f"*Citation audit (lexical, no LLM): {audit['supported']}/{audit['cited_sentences']} cited sentences "
        f"matched their sources{f' ({rate:.0%})' if rate is not None else ''}; {len(audit['issues'])} issue(s) flagged.*",
    ]
    doc = f"# {title}\n\n{clean.strip()}\n\n{bibliography(ledger.registry.all(), cited)}" + "\n".join(appendix) + "\n"
    out = {"title": title, "removed_invalid_citations": sorted(invalid), "audit": audit, "markdown_chars": len(doc)}
    if save:
        folder = Path(get_settings().workspace) / "reports"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{slugify(title)}.md"
        path.write_text(doc, encoding="utf-8")
        out["path"] = str(path)
    else:
        out["markdown"] = doc
    return out
