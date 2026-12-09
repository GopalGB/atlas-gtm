"""Heuristic source credibility scoring.

Deliberately simple and transparent: a domain-tier prior that the synthesis step uses to
weigh conflicting evidence and that readers see next to every source. Extend the lists for
your industry (e.g. add court/regulator domains for legal work, or trade journals).
"""

from __future__ import annotations

from urllib.parse import urlsplit

# (tier name, score, domain suffixes or exact hosts)
_TIERS: list[tuple[str, float, tuple[str, ...]]] = [
    (
        "primary-official",
        0.95,
        (".gov", ".gov.uk", ".gov.in", ".gc.ca", ".europa.eu", ".int", "sec.gov", "courtlistener.com",
         "legislation.gov.uk", "eur-lex.europa.eu", "federalregister.gov"),
    ),
    (
        "academic",
        0.9,
        (".edu", ".ac.uk", ".ac.in", "arxiv.org", "nature.com", "science.org", "sciencedirect.com",
         "springer.com", "nih.gov", "pubmed.ncbi.nlm.nih.gov", "ssrn.com", "jstor.org", "acm.org", "ieee.org"),
    ),
    (
        "tier1-news",
        0.85,
        ("reuters.com", "apnews.com", "bloomberg.com", "ft.com", "wsj.com", "nytimes.com", "economist.com",
         "bbc.co.uk", "bbc.com", "theguardian.com", "cnbc.com", "axios.com", "techcrunch.com", "theinformation.com"),
    ),
    (
        "industry-research",
        0.75,
        ("gartner.com", "forrester.com", "mckinsey.com", "bcg.com", "bain.com", "deloitte.com", "pwc.com",
         "statista.com", "pitchbook.com", "crunchbase.com", "cbinsights.com", "idc.com"),
    ),
    (
        "reference",
        0.6,
        ("wikipedia.org", "investopedia.com", "britannica.com"),
    ),
    (
        "community",
        0.35,
        ("reddit.com", "quora.com", "medium.com", "substack.com", "news.ycombinator.com", "x.com", "twitter.com"),
    ),
]


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower().removeprefix("www.")


def score_source(url: str, title: str = "") -> tuple[float, str]:
    """Return (score 0..1, tier name) for a URL."""
    host = _host(url)
    if not host:
        return 0.3, "unknown"
    for tier, score, patterns in _TIERS:
        for p in patterns:
            if p.startswith("."):
                if host.endswith(p):
                    return score, tier
            elif host == p or host.endswith("." + p):
                return score, tier
    # Press releases and vendor pages are useful for "what does company X say about itself".
    if any(k in host for k in ("prnewswire", "businesswire", "globenewswire")):
        return 0.55, "press-release"
    return 0.5, "general-web"
