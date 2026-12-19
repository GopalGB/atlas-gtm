"""Evidence ledger: every claim Atlas reports is tied to a verbatim quote from a source.

Claude's web search tool returns text blocks with native citations (url + cited_text).
We turn those into `Evidence` records, register every source we saw, and later verify
each claim against its quotes before it is allowed into a report.
"""

from __future__ import annotations

import re
import threading
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit, urlunsplit

from .credibility import score_source


def _get(obj, key, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    netloc = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/") or "/"
    # Drop fragments and common tracking params.
    query = "&".join(
        p for p in parts.query.split("&") if p and not p.lower().startswith(("utm_", "ref=", "fbclid", "gclid"))
    )
    return urlunsplit((parts.scheme.lower() or "https", netloc, path, query, ""))


@dataclass
class Source:
    id: int
    url: str
    title: str
    page_age: str | None = None
    credibility: float = 0.5
    tier: str = "unknown"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Quote:
    source_id: int
    text: str


@dataclass
class Evidence:
    id: str
    question_id: str
    claim: str
    quotes: list[Quote] = field(default_factory=list)
    verdict: str = "unverified"  # supported | partial | unsupported | unverified
    note: str = ""

    @property
    def source_ids(self) -> list[int]:
        seen: list[int] = []
        for q in self.quotes:
            if q.source_id not in seen:
                seen.append(q.source_id)
        return seen

    def to_dict(self) -> dict:
        d = asdict(self)
        d["source_ids"] = self.source_ids
        return d


class SourceRegistry:
    """Thread-safe, de-duplicating registry of every source seen in a run."""

    def __init__(self) -> None:
        self._by_url: dict[str, Source] = {}
        self._by_id: dict[int, Source] = {}
        self._lock = threading.Lock()

    @classmethod
    def restore(cls, sources: list[dict]) -> SourceRegistry:
        reg = cls()
        for d in sources:
            src = Source(**{k: d[k] for k in ("id", "url", "title", "page_age", "credibility", "tier") if k in d})
            reg._by_url[normalize_url(src.url)] = src
            reg._by_id[src.id] = src
        return reg

    def add(self, url: str, title: str = "", page_age: str | None = None) -> Source:
        key = normalize_url(url)
        with self._lock:
            existing = self._by_url.get(key)
            if existing:
                if title and not existing.title:
                    existing.title = title
                return existing
            credibility, tier = score_source(url, title)
            src = Source(
                id=len(self._by_id) + 1,
                url=url,
                title=title or url,
                page_age=page_age,
                credibility=credibility,
                tier=tier,
            )
            self._by_url[key] = src
            self._by_id[src.id] = src
            return src

    def find_by_title(self, title: str) -> Source | None:
        title = (title or "").strip().lower()
        if not title:
            return None
        with self._lock:
            for src in self._by_id.values():
                if src.title.strip().lower() == title:
                    return src
        return None

    def get(self, source_id: int) -> Source | None:
        return self._by_id.get(source_id)

    def all(self) -> list[Source]:
        return sorted(self._by_id.values(), key=lambda s: s.id)

    def __len__(self) -> int:
        return len(self._by_id)


@dataclass
class ExtractedFindings:
    evidence: list[Evidence]
    narrative: str  # all text the model wrote, citations stripped
    uncited_text: str  # text with no citation attached (treated as analysis, not fact)


def extract_findings(content_blocks, registry: SourceRegistry, question_id: str) -> ExtractedFindings:
    """Walk a response's content blocks and build the evidence ledger for one question."""
    evidence: list[Evidence] = []
    narrative_parts: list[str] = []
    uncited_parts: list[str] = []

    # First pass: register every source the model retrieved.
    for block in content_blocks:
        btype = _get(block, "type")
        if btype == "web_search_tool_result":
            results = _get(block, "content")
            if isinstance(results, list):
                for r in results:
                    if _get(r, "type") == "web_search_result" and _get(r, "url"):
                        registry.add(_get(r, "url"), _get(r, "title", ""), _get(r, "page_age"))
        elif btype == "web_fetch_tool_result":
            result = _get(block, "content")
            if _get(result, "type") == "web_fetch_result" and _get(result, "url"):
                doc = _get(result, "content")
                registry.add(_get(result, "url"), _get(doc, "title", "") or "")

    # Second pass: turn cited text into evidence.
    for block in content_blocks:
        if _get(block, "type") != "text":
            continue
        text = (_get(block, "text") or "").strip()
        if not text:
            continue
        narrative_parts.append(text)
        citations = _get(block, "citations") or []
        quotes: list[Quote] = []
        for c in citations:
            url = _get(c, "url")
            src = None
            if url:
                src = registry.add(url, _get(c, "title", "") or "")
            else:
                src = registry.find_by_title(_get(c, "document_title", "") or "")
            cited = (_get(c, "cited_text") or "").strip()
            if src and cited:
                quotes.append(Quote(source_id=src.id, text=cited))
        if quotes:
            evidence.append(
                Evidence(id=f"{question_id}-e{len(evidence) + 1}", question_id=question_id, claim=text, quotes=quotes)
            )
        else:
            uncited_parts.append(text)

    return ExtractedFindings(
        evidence=evidence,
        narrative="\n".join(narrative_parts),
        uncited_text="\n".join(uncited_parts),
    )


_CITE_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def validate_report_citations(markdown: str, valid_ids: set[int]) -> tuple[str, set[int], set[int]]:
    """Remove citation markers that point at sources we don't have.

    Returns (clean_markdown, cited_ids, invalid_ids).
    """
    cited: set[int] = set()
    invalid: set[int] = set()

    def repl(match: re.Match) -> str:
        ids = [int(x) for x in re.split(r"\s*,\s*", match.group(1))]
        keep = [i for i in ids if i in valid_ids]
        invalid.update(i for i in ids if i not in valid_ids)
        cited.update(keep)
        return f"[{', '.join(str(i) for i in keep)}]" if keep else ""

    clean = _CITE_RE.sub(repl, markdown)
    return clean, cited, invalid


def bibliography(sources: list[Source], cited_ids: set[int]) -> str:
    lines = ["## Sources", ""]
    for src in sources:
        if src.id in cited_ids:
            age = f" ({src.page_age})" if src.page_age else ""
            title = src.title.replace("[", "(").replace("]", ")")
            lines.append(f"- [{src.id}] [{title}]({src.url}){age} - credibility: {src.tier}")
    return "\n".join(lines) + "\n"
