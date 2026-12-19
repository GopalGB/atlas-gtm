"""Lead generation without LLM tokens: discover -> enrich -> hiring signals -> ICP score -> export.

Everything is computed from public, first-party sources (the company's own website, public
job-board APIs, search results) with transparent rules, so every score comes with reasons.
Only role-based emails (info@, sales@ ...) are collected; personal contact data is out of scope.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from . import firmographics, jobboards
from .config import get_settings
from .extract import Page, organization_facts, parse_html, truncate
from .http import fetcher
from .outreach import _LEGAL_SUFFIX
from .search import search
from .store import Workspace
from .techstack import detect

# ---------------------------------------------------------------------- domains
_MULTI_TLD_SECOND = {"co", "com", "org", "net", "ac", "gov", "edu", "ltd", "plc"}
NON_COMPANY_DOMAINS = {
    "wikipedia.org", "linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com",
    "reddit.com", "medium.com", "github.com", "quora.com", "news.ycombinator.com", "ycombinator.com",
    "crunchbase.com", "g2.com", "capterra.com", "producthunt.com", "techcrunch.com", "forbes.com",
    "bloomberg.com", "reuters.com", "businessinsider.com", "wsj.com", "nytimes.com", "cnbc.com",
    "theverge.com", "wired.com", "google.com", "apple.com", "amazon.com", "microsoft.com", "gartner.com",
    "statista.com", "news.google.com", "substack.com", "glassdoor.com", "indeed.com", "builtin.com",
    "tracxn.com", "pitchbook.com", "zoominfo.com", "apollo.io", "owler.com", "cbinsights.com", "trustpilot.com",
    # share buttons, app stores, link shorteners, developer docs
    "whatsapp.com", "wa.me", "t.me", "telegram.org", "pinterest.com", "tiktok.com", "threads.net", "bit.ly",
    "discord.gg", "react.dev", "npmjs.com", "pypi.org", "stackoverflow.com", "w3.org", "mozilla.org",
}
# Hosting platforms: the registrable domain is the host, and each subdomain is somebody's site.
HOSTING_PLATFORMS = {
    "vercel.app", "netlify.app", "github.io", "herokuapp.com", "pages.dev", "web.app", "firebaseapp.com",
    "onrender.com", "fly.dev", "notion.site", "wordpress.com", "blogspot.com", "wixsite.com", "framer.website",
    "webflow.io", "carrd.co", "super.site", "replit.app", "streamlit.app", "glitch.me", "azurewebsites.net",
}
NON_COMPANY_DOMAINS |= HOSTING_PLATFORMS

# Publishers and directories: never a candidate themselves, but their "top N startups" articles are
# read for the companies they link to.
LIST_PUBLISHERS = {
    "medium.com", "substack.com", "builtin.com", "techcrunch.com", "forbes.com", "bloomberg.com", "reuters.com",
    "businessinsider.com", "wsj.com", "nytimes.com", "cnbc.com", "theverge.com", "wired.com",
    "inc42.com", "yourstory.com", "entrackr.com", "economictimes.com", "indiatimes.com", "livemint.com",
    "moneycontrol.com", "techinasia.com", "venturebeat.com", "sifted.eu", "fintechfutures.com", "finextra.com",
    "thepaypers.com", "pymnts.com", "axios.com", "ft.com", "theinformation.com", "inc.com", "fastcompany.com",
    "zdnet.com", "techradar.com", "eu-startups.com", "tech.eu", "businesswire.com", "prnewswire.com",
    "globenewswire.com",
}
NON_COMPANY_DOMAINS |= LIST_PUBLISHERS

_SHARE_PATH = re.compile(r"/(share|sharer|intent/tweet|send\b|shareArticle)", re.I)
MIN_GITHUB_STARS = 200  # below this a repo is usually a demo, not a company


def root_domain(url_or_domain: str) -> str:
    """Registrable domain of a URL or host: 'https://blog.acme.co.uk/x' -> 'acme.co.uk'.
    IP addresses and single-label hosts come back unchanged, and a site on a hosting platform
    keeps its own subdomain ('acme.vercel.app'), since 'vercel.app' is not the company."""
    text = url_or_domain.strip()
    host = (urlsplit(text if "//" in text else "https://" + text).hostname or "").removeprefix("www.")
    parts = host.split(".")
    if len(parts) < 3 or ":" in host or all(p.isdigit() for p in parts):
        return host
    if ".".join(parts[-2:]) in HOSTING_PLATFORMS:
        return ".".join(parts[-3:])
    if len(parts[-1]) == 2 and parts[-2] in _MULTI_TLD_SECOND:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _not_a_company(domain: str, skip: set[str]) -> bool:
    return domain in skip or domain.split(".", 1)[-1] in HOSTING_PLATFORMS


# ---------------------------------------------------------------------- ICP
class ICP(BaseModel):
    """Ideal customer profile. Every field is optional; unknown data never counts against a lead."""

    name: str = "default"
    keywords: list[str] = Field(default_factory=list, description="Terms on the site that indicate fit")
    negative_keywords: list[str] = Field(default_factory=list, description="Terms that disqualify")
    tech_any: list[str] = Field(default_factory=list, description="Boost if the site uses any of these")
    tech_none: list[str] = Field(default_factory=list, description="Disqualify if the site uses any (e.g. a competitor)")
    countries: list[str] = Field(default_factory=list, description="Country names or ISO codes, e.g. ['IN','US']")
    min_employees: int | None = None
    max_employees: int | None = None
    require_pages: list[str] = Field(default_factory=list, description="e.g. ['pricing','careers','docs']")
    hiring_departments: list[str] = Field(default_factory=list, description="e.g. ['engineering','sales']")
    gtm_motion: str | None = Field(None, description="'sales-led', 'product-led' or None")
    weights: dict[str, float] = Field(
        default_factory=lambda: {"keywords": 0.35, "hiring": 0.2, "tech": 0.15, "geo": 0.1, "size": 0.1, "pages": 0.1}
    )


# ---------------------------------------------------------------------- page discovery
_PAGE_RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # kind: (path fragments, anchor text fragments)
    "pricing": (("/pricing", "/plans"), ("pricing", "plans")),
    "careers": (("/careers", "/jobs", "/join", "/work-with-us"), ("careers", "jobs", "we're hiring", "join us", "join our team")),
    "about": (("/about", "/company", "/team"), ("about", "our story", "company")),
    "customers": (("/customers", "/case-studies", "/case_studies", "/stories"), ("customers", "case studies")),
    "docs": (("/docs", "/developers", "/api", "/documentation"), ("docs", "documentation", "developers", "api reference")),
    "blog": (("/blog", "/resources", "/insights"), ("blog",)),
    "contact": (("/contact",), ("contact",)),
    "security": (("/security", "/trust"), ("security", "trust center")),
    "integrations": (("/integrations", "/marketplace", "/apps"), ("integrations",)),
    "demo": (("/demo", "/request-demo", "/book-a-demo"), ("book a demo", "request a demo", "get a demo", "talk to sales", "contact sales")),
    "signup": (("/signup", "/sign-up", "/register", "/start"), ("sign up", "get started free", "start free", "try for free", "start your free trial")),
}
_ROLE_EMAIL = re.compile(r"^(info|hello|hi|contact|sales|support|help|team|press|media|partners?|marketing|"
                         r"business|bd|careers|jobs|hr|privacy|legal|security|billing|admin|office|enquiries|inquiries)@")
_COUNTRY_TLDS = {"in": "IN", "uk": "GB", "de": "DE", "fr": "FR", "ca": "CA", "au": "AU", "sg": "SG", "ae": "AE",
                 "nl": "NL", "es": "ES", "it": "IT", "se": "SE", "br": "BR", "jp": "JP", "ie": "IE", "ch": "CH",
                 "il": "IL", "nz": "NZ", "za": "ZA", "mx": "MX", "id": "ID", "my": "MY", "ph": "PH", "pk": "PK"}
_PHONE_PREFIX = {"+91": "IN", "+44": "GB", "+49": "DE", "+33": "FR", "+61": "AU", "+65": "SG", "+971": "AE",
                 "+31": "NL", "+34": "ES", "+39": "IT", "+46": "SE", "+55": "BR", "+81": "JP", "+353": "IE",
                 "+41": "CH", "+972": "IL", "+64": "NZ", "+27": "ZA", "+52": "MX", "+1": "US/CA"}
_COUNTRY_NAMES = {"india": "IN", "united states": "US", "usa": "US", "united kingdom": "GB", "germany": "DE",
                  "france": "FR", "canada": "CA", "australia": "AU", "singapore": "SG", "united arab emirates": "AE",
                  "netherlands": "NL", "spain": "ES", "italy": "IT", "sweden": "SE", "brazil": "BR", "japan": "JP",
                  "ireland": "IE", "switzerland": "CH", "israel": "IL", "malaysia": "MY", "indonesia": "ID",
                  "philippines": "PH", "pakistan": "PK", "mexico": "MX", "new zealand": "NZ", "south africa": "ZA",
                  "poland": "PL", "portugal": "PT", "denmark": "DK", "norway": "NO", "finland": "FI", "estonia": "EE"}
# Major hubs that show up as ATS job locations without a country name.
_CITY_COUNTRY = {"bengaluru": "IN", "bangalore": "IN", "mumbai": "IN", "gurugram": "IN", "gurgaon": "IN",
                 "new delhi": "IN", "delhi": "IN", "hyderabad": "IN", "pune": "IN", "chennai": "IN", "noida": "IN",
                 "san francisco": "US", "new york": "US", "seattle": "US", "austin": "US", "boston": "US",
                 "los angeles": "US", "chicago": "US", "denver": "US", "atlanta": "US", "miami": "US",
                 "london": "GB", "manchester": "GB", "berlin": "DE", "munich": "DE", "paris": "FR", "toronto": "CA",
                 "vancouver": "CA", "sydney": "AU", "melbourne": "AU", "dubai": "AE", "abu dhabi": "AE",
                 "amsterdam": "NL", "dublin": "IE", "tel aviv": "IL", "tokyo": "JP", "kuala lumpur": "MY",
                 "jakarta": "ID", "sao paulo": "BR", "são paulo": "BR", "stockholm": "SE", "zurich": "CH",
                 "warsaw": "PL", "lisbon": "PT", "copenhagen": "DK", "madrid": "ES", "barcelona": "ES"}
_ISO2 = set(_COUNTRY_NAMES.values()) | {"GB", "US"}


def _page_match(path: str, low_text: str, sub: str, kind: str, paths, texts) -> int | None:
    """How well a link matches a key page kind: 0 = section index, 1 = exact anchor text,
    2 = a page inside the section, 3 = anchor text mention; None = no match."""
    p_norm = path.rstrip("/") or "/"
    if any(p_norm == p for p in paths) or (kind == "docs" and sub in {"docs", "developers", "developer"}):
        return 0
    if any(t == low_text for t in texts):
        return 1
    if any(p_norm.startswith(p + "/") or p_norm.startswith(p + "-") for p in paths):
        return 2
    if any(len(t) > 6 and t in low_text for t in texts):
        return 3
    return None


def _find_pages(page: Page) -> dict[str, str]:
    """Key pages (pricing, careers, docs...), preferring a section's index over a page inside it."""
    best: dict[str, tuple[tuple[int, int, int], str]] = {}
    host_root = root_domain(page.url)
    for url, text in page.links:
        if root_domain(url) != host_root:
            continue
        path, low_text = urlsplit(url).path.lower(), text.lower()
        sub = urlsplit(url).netloc.lower().split(".")[0]
        for kind, (paths, texts) in _PAGE_RULES.items():
            rank = _page_match(path, low_text, sub, kind, paths, texts)
            if rank is None:
                continue
            key = (rank, path.strip("/").count("/"), len(path))
            if kind not in best or key < best[kind][0]:
                best[kind] = (key, url)
    return {kind: url for kind, (_, url) in best.items()}


def _employees(value) -> tuple[int | None, int | None]:
    if value is None:
        return None, None
    if isinstance(value, (int, float)):
        return int(value), int(value)
    if isinstance(value, dict):
        lo, hi = value.get("minValue"), value.get("maxValue")
        return (int(lo) if lo else None), (int(hi) if hi else None)
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", str(value))]
    if not nums:
        return None, None
    return min(nums), max(nums)


def _address_countries(addr) -> list[str]:
    """ISO codes from a schema.org address (dict, list of dicts, or free text)."""
    out: list[str] = []
    for item in addr if isinstance(addr, list) else [addr]:
        if isinstance(item, dict):
            country = item.get("addressCountry")
            if isinstance(country, dict):
                country = country.get("name") or country.get("identifier")
            country = str(country or "").strip()
            if country.upper() in _ISO2 or (len(country) == 2 and country.isalpha()):
                out.append("GB" if country.upper() == "UK" else country.upper())
            elif country.lower() in _COUNTRY_NAMES:
                out.append(_COUNTRY_NAMES[country.lower()])
            text = " ".join(str(v) for v in item.values()).lower()
        else:
            text = str(item or "").lower()
        out.extend(code for name, code in _COUNTRY_NAMES.items() if re.search(rf"\b{name}\b", text))
    return list(dict.fromkeys(out))


def _location_country(location: str) -> str | None:
    loc = location.lower()
    for name, code in _COUNTRY_NAMES.items():
        if re.search(rf"\b{name}\b", loc):
            return code
    for city, code in _CITY_COUNTRY.items():
        if re.search(rf"\b{city}\b", loc):
            return code
    return None


def _country_votes(domain: str, facts: dict, phones: list[str], text: str,
                   job_locations: dict[str, int] | None = None, registered: str | None = None) -> Counter:
    """Weighted evidence for where a company operates: structured address 3, headquarters country on
    record (Wikidata) 3, job locations (one per open role, capped at 6), country TLD 2, phone prefix 1,
    footer text 1."""
    votes: Counter = Counter()
    if registered:
        votes[registered] += 3
    tld = domain.rsplit(".", 1)[-1]
    if tld in _COUNTRY_TLDS:
        votes[_COUNTRY_TLDS[tld]] += 2
    for code in _address_countries(facts.get("address")):
        votes[code] += 3
    for phone in phones:
        p = phone.replace(" ", "")
        for prefix in sorted(_PHONE_PREFIX, key=len, reverse=True):
            if p.startswith(prefix):
                votes[_PHONE_PREFIX[prefix]] += 1
                break
    tail = text[-3000:].lower()  # footers often carry the registered address
    for name, code in _COUNTRY_NAMES.items():
        if re.search(rf"\b{name}\b", tail):
            votes[code] += 1
    job_counts: Counter = Counter()
    for loc, n in (job_locations or {}).items():
        code = _location_country(loc)
        if code:
            job_counts[code] += n
    for code, n in job_counts.items():
        votes[code] += min(int(n), 6)
    return votes


def _country_hints(domain: str, facts: dict, phones: list[str], text: str,
                   job_locations: dict[str, int] | None = None) -> list[str]:
    return [c for c, _ in _country_votes(domain, facts, phones, text, job_locations).most_common()]


def _pricing_signals(text: str) -> dict:
    low = text.lower()
    prices = re.findall(r"[$€£₹]\s?\d[\d,]*(?:\.\d+)?(?:\s?/\s?(?:mo|month|user|seat|yr|year))?", text)
    return {
        "free_plan": bool(re.search(r"\bfree (plan|tier|forever)\b|\$0\b", low)),
        "free_trial": "free trial" in low or "try free" in low,
        "contact_sales": any(k in low for k in ("contact sales", "talk to sales", "custom pricing", "contact us for pricing")),
        "per_seat": any(k in low for k in ("per user", "per seat", "/user", "/seat")),
        "usage_based": any(k in low for k in ("per request", "per api call", "usage-based", "pay as you go", "per transaction")),
        "enterprise_tier": "enterprise" in low,
        "price_points": list(dict.fromkeys(p.strip() for p in prices))[:8],
    }


# ---------------------------------------------------------------------- hiring signals
_DEPARTMENTS = {  # checked in order: specific role families first
    "product": ("product manager", "product owner", "head of product", "product lead", "product management"),
    "people": ("recruit", "talent", "people", "hr ", "hrbp", "human resources", "hr business partner"),
    "customer success": ("customer success", "support", "implementation", "onboarding", "solutions engineer", "customer experience"),
    "sales": ("account executive", "sales", "sdr", "bdr", "business development", "account manager", "partnership"),
    "security": ("security",),
    "engineering": ("engineer", "enginer", "developer", "devops", "sre", "architect", "backend", "frontend", "full stack",
                    "mobile", "qa", "platform", "database", "dba"),
    "data/ai": ("data", "machine learning", "ml ", "ai ", "analytics", "scientist"),
    "marketing": ("marketing", "growth", "content", "seo", "brand", "demand gen", "communications", "pr "),
    "design": ("designer", "ux", "ui ", "design"),
    "finance": ("finance", "accountant", "controller", "fp&a", "treasury"),
    "legal/compliance": ("legal", "counsel", "compliance", "risk", "privacy"),
    "operations": ("operations", "revops", "revenue operations", "bizops", "supply chain"),
}


# department -> (min open roles, how the signal reads after "<company> is ...")
_SIGNAL_RULES = {
    "sales": (3, "scaling its sales team"),
    "marketing": (2, "investing in marketing"),
    "engineering": (4, "growing engineering"),
    "product": (3, "expanding product management"),
    "data/ai": (3, "investing in data and AI"),
    "legal/compliance": (2, "expanding risk and compliance"),
    "security": (2, "investing in security"),
    "customer success": (3, "scaling customer success"),
    "operations": (3, "building out operations"),
}


def _department(title: str) -> str:
    t = f" {title.lower()} "
    for dept, keys in _DEPARTMENTS.items():
        if any(k in t for k in keys):
            return dept
    return "other"


def _same_company(a: str, b: str) -> bool:
    """'Acme Pay Inc.' and 'acme pay' are the same company; 'Apollo' and 'Apollo GraphQL' are not."""
    def norm(name: str) -> str:
        name = _LEGAL_SUFFIX.sub("", (name or "").strip().lower())
        return re.sub(r"[^a-z0-9]", "", name)

    return bool(norm(a)) and norm(a) == norm(b)


def hiring_signals(domain: str, html_hint: str = "", guess: bool = True, company: str = "",
                   refresh: bool = False) -> dict:
    """Open roles from the company's public job board (see jobboards.SUPPORTED)."""
    domain = root_domain(domain)
    boards = [(ats, token, "link-on-site") for ats, token in jobboards.find_boards(html_hint)]
    if not boards and guess:
        token = domain.split(".")[0]
        boards = [(ats, token, "guessed-token") for ats in jobboards.GUESSABLE]
    board, used = None, None
    lookup_errors: list[str] = []
    for ats, token, matched_by in boards:
        found, error = jobboards.read_board(ats, token, refresh)
        if error:
            lookup_errors.append(error)
        if found is None:
            continue
        linked = matched_by == "link-on-site"
        # A link on the site is authoritative, even when the board is empty. A guessed token only
        # counts when it has roles (an empty board under that name may be anyone's): keep the largest.
        if (board is None and (linked or found.total)) or (board is not None and found.total > board.total):
            board, used = found, {"ats": ats, "token": token, "matched_by": matched_by}
        if linked and found.total:
            break
    if board is None:
        note = ("no public job board found (the company may use another ATS, or not be hiring): "
                "hiring is unknown, not zero")
        if lookup_errors:  # we could not even ask
            note = f"job board lookups failed ({'; '.join(lookup_errors[:3])}): hiring is unknown, not zero"
        return {"domain": domain, "open_roles": 0, "ats": None, "note": note}

    jobs = board.jobs
    # A guessed board is only as good as the name match. It is confirmed when its postings live on the
    # company's own domain, or when the board is registered under the name the company's site uses.
    verified = used["matched_by"] == "link-on-site" or any(root_domain(j["url"]) == domain for j in jobs if j.get("url"))
    board_company = board.company
    if not verified and company:
        if not board_company and board.ats == "greenhouse":
            board_company = jobboards.greenhouse_company(board.token)
        verified = _same_company(board_company, company)
    used["board_verified"] = verified
    if board_company:
        used["board_company"] = board_company
    if not board.total:
        return {"domain": domain, "open_roles": 0, **used, "by_department": {}, "top_locations": {}, "signals": [],
                "sample_titles": [], "note": "the company's job board lists no open roles"}
    by_dept = Counter(_department(j["title"]) for j in jobs)
    locations = Counter(str(j.get("location")) for j in jobs if j.get("location"))
    signals = []
    for dept, (minimum, phrase) in _SIGNAL_RULES.items():
        n = by_dept.get(dept, 0)
        if n >= minimum:
            signals.append(f"{phrase} ({n} open roles)")
    if any("revops" in j["title"].lower() or "revenue operations" in j["title"].lower() for j in jobs):
        signals.append("hiring RevOps (GTM tooling decisions likely)")
    if any(re.search(r"\b(first|founding)\b", j["title"].lower()) for j in jobs):
        signals.append("founding/first-of-function hire (new team being built)")
    notes = []
    if board.total > len(jobs):
        notes.append(f"departments, locations and signals are from the first {len(jobs)} of {board.total} roles")
    if not verified:
        notes.append(f"board found by guessing the token '{used['token']}' from the domain; "
                     "check it is this company before quoting these roles")
    return {
        "domain": domain,
        "open_roles": board.total,
        **used,
        "by_department": dict(by_dept.most_common()),
        "top_locations": dict(locations.most_common(5)),
        "signals": signals,
        "sample_titles": [j["title"] for j in jobs[:15]],
        **({"note": "; ".join(notes)} if notes else {}),
    }


# ---------------------------------------------------------------------- enrichment
def company_name(page: Page, domain: str) -> str:
    """What the site calls the company: schema.org name, then og:site_name, then the title's first part."""
    name = organization_facts(page).get("name") or page.site_name or re.split(r"\s[|\-–—:]\s", page.title)[0].strip()
    return str(name or domain)


def enrich_company(domain: str, max_pages: int = 4, include_hiring: bool = True, save: bool = True,
                   include_firmographics: bool = True, refresh: bool = False) -> dict:
    """`refresh=True` reads the site and job board again instead of using the day's cached copies."""
    domain = root_domain(domain)
    if not domain:
        return {"domain": domain, "ok": False, "error": "not a domain or URL"}
    f = fetcher()
    home = f.get(f"https://{domain}", refresh=refresh)
    if not home.ok and "." in domain and not domain.replace(".", "").isdigit():
        first = home
        home = f.get(f"https://www.{domain}", refresh=refresh)
        if not home.ok:
            home = first  # the bare domain's error is the one worth reporting
    if not home.ok:
        hint = " (the site refuses automated clients)" if home.status in (401, 403) else ""
        return {"domain": domain, "ok": False, "error": f"could not read https://{domain}: {home.error}{hint}"}
    page = parse_html(home.text, home.url)
    pages = _find_pages(page)

    extra_html = [home.text]
    texts = {"home": page.text}
    priority = [k for k in ("about", "pricing", "careers", "customers") if k in pages][:max_pages]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for kind, resp in zip(priority, pool.map(lambda k: f.get(pages[k], refresh=refresh), priority)):
            if resp.ok:
                sub = parse_html(resp.text, resp.url)
                texts[kind] = sub.text
                extra_html.append(resp.text)
                page.emails.extend(e for e in sub.emails if e not in page.emails)
                page.phones.extend(p for p in sub.phones if p not in page.phones)
                for k, v in sub.socials.items():
                    page.socials.setdefault(k, v)

    facts = organization_facts(page)
    all_html = "\n".join(extra_html)
    tech = detect(all_html, home.headers, page.generator)
    lo, hi = _employees(facts.get("numberOfEmployees"))
    gtm = []
    if "demo" in pages or "contact sales" in all_html.lower():
        gtm.append("sales-led")
    if "signup" in pages or re.search(r"start (your )?free|sign up free|try (it )?free", all_html.lower()):
        gtm.append("product-led")
    profile = {
        "ok": True,
        "domain": domain,
        "enriched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "url": home.url,
        "name": company_name(page, domain),
        "title": page.title,
        "description": page.description or (facts.get("description") or ""),
        "facts": {k: v for k, v in facts.items() if k in ("legalName", "foundingDate", "numberOfEmployees", "address", "founder")},
        "employees": {"min": lo, "max": hi} if lo or hi else None,
        "country": None,
        "country_hints": [],
        "gtm_motion": gtm or ["unknown"],
        "pages": pages,
        "pricing": _pricing_signals(texts["pricing"]) if "pricing" in texts else None,
        "tech": tech,
        "socials": page.socials,
        "role_emails": [e for e in page.emails if _ROLE_EMAIL.match(e)][:6],
        "phones": page.phones[:3],
        "headings": [h for _, h in page.headings[:12]],
        "text_sample": truncate(page.text, 1500),
        "about_sample": truncate(texts.get("about", ""), 1500),
    }
    if include_hiring:
        profile["hiring"] = hiring_signals(domain, html_hint=all_html, company=profile["name"], refresh=refresh)
    firmo = None
    if include_firmographics:
        firmo, firmo_error = firmographics.lookup(domain, refresh)
        profile["firmographics"] = firmo if firmo or not firmo_error else {"error": firmo_error}
    if firmo:
        # The company's own site wins; the public record fills what the site does not say.
        if not profile["employees"] and firmo.get("employees"):
            profile["employees"] = {"min": firmo["employees"], "max": firmo["employees"], "source": "wikidata",
                                    **({"as_of": firmo["employees_as_of"]} if firmo.get("employees_as_of") else {})}
        if firmo.get("founded"):
            profile["facts"].setdefault("foundingDate", firmo["founded"])
    votes = _country_votes(domain, facts, page.phones, texts.get("about", "") + page.text,
                           (profile.get("hiring") or {}).get("top_locations"), (firmo or {}).get("country"))
    profile["country_hints"] = [c for c, _ in votes.most_common()]
    profile["country"] = profile["country_hints"][0] if votes else None
    if save:
        Workspace(get_settings().workspace).upsert_account(domain, profile["name"], profile)
    return profile


# ---------------------------------------------------------------------- changes since the last look
_PRICING_FLAGS = {"free_plan": "a free plan", "free_trial": "a free trial", "contact_sales": "contact-sales pricing",
                  "per_seat": "per-seat pricing", "usage_based": "usage-based pricing", "enterprise_tier": "an enterprise tier"}


def diff_profiles(old: dict, new: dict) -> list[dict]:
    """What changed between two enrichments of the same company, as {kind, change, ...detail} items."""
    out: list[dict] = []

    def add(kind: str, change: str, **detail) -> None:
        out.append({"kind": kind, "change": change, **detail})

    oh, nh = old.get("hiring") or {}, new.get("hiring") or {}
    if nh.get("ats") and not oh.get("ats"):
        add("hiring", f"job board found ({nh['ats']}): {nh.get('open_roles', 0)} open roles", to=nh.get("open_roles", 0))
    elif nh.get("ats") and oh.get("ats"):
        was, now = oh.get("open_roles", 0), nh.get("open_roles", 0)
        if was != now:
            add("hiring", f"open roles {was} -> {now}", **{"from": was, "to": now})
        ob, nb = oh.get("by_department") or {}, nh.get("by_department") or {}
        for dept in sorted(set(ob) | set(nb)):
            if dept != "other" and abs(nb.get(dept, 0) - ob.get(dept, 0)) >= 2:
                add("hiring", f"{dept} roles {ob.get(dept, 0)} -> {nb.get(dept, 0)}", department=dept,
                    **{"from": ob.get(dept, 0), "to": nb.get(dept, 0)})
        for sig in nh.get("signals") or []:
            if sig.split(" (")[0] not in {s.split(" (")[0] for s in oh.get("signals") or []}:
                add("hiring", f"new signal: {sig}", signal=sig)

    ot = {t["name"]: t["category"] for t in old.get("tech") or []}
    nt = {t["name"]: t["category"] for t in new.get("tech") or []}
    for name in sorted(set(nt) - set(ot)):
        add("tech", f"started using {name} ({nt[name]})", tech=name, category=nt[name])
    for name in sorted(set(ot) - set(nt)):
        add("tech", f"stopped using {name} ({ot[name]})", tech=name, category=ot[name])

    op, np_ = old.get("pricing") or {}, new.get("pricing") or {}
    if op and np_:  # both looks read a pricing page, so a difference is a real change
        for flag, label in _PRICING_FLAGS.items():
            if bool(op.get(flag)) != bool(np_.get(flag)):
                add("pricing", f"{'added' if np_.get(flag) else 'dropped'} {label}", flag=flag)
        added = [x for x in np_.get("price_points") or [] if x not in (op.get("price_points") or [])]
        gone = [x for x in op.get("price_points") or [] if x not in (np_.get("price_points") or [])]
        if added or gone:
            add("pricing", "price points changed", added=added, removed=gone)

    okinds, nkinds = set(old.get("pages") or {}), set(new.get("pages") or {})
    for kind in sorted(nkinds - okinds):
        add("pages", f"new {kind} page", page=kind, url=new["pages"][kind])
    for kind in sorted(okinds - nkinds):
        add("pages", f"{kind} page no longer linked from the home page", page=kind)

    for field_, label in (("title", "home page title"), ("description", "site description")):
        if (old.get(field_) or "") != (new.get(field_) or "") and new.get(field_):
            add("messaging", f"{label} changed", **{"from": old.get(field_) or "", "to": new[field_]})
    oe, ne = old.get("employees") or {}, new.get("employees") or {}
    if ne and (oe.get("min"), oe.get("max")) != (ne.get("min"), ne.get("max")):
        add("size", f"employees {oe.get('min') or '?'}-{oe.get('max') or '?'} -> {ne.get('min')}-{ne.get('max')}")
    return out


def account_changes(domain: str) -> dict:
    """Read the company again and report what changed since the saved enrichment. The first call for a
    company saves the baseline. Each later call with changes is appended to workspace/changes/."""
    domain = root_domain(domain)
    ws = Workspace(get_settings().workspace)
    saved = ws.get_account(domain)
    new = enrich_company(domain, save=False, refresh=bool(saved))
    if not new.get("ok", True):
        return new
    if not saved or not saved["data"].get("ok", True):
        ws.upsert_account(domain, new["name"], new)
        return {"domain": domain, "status": "first snapshot saved", "changed": None,
                "next": "call again later (e.g. weekly) to see what changed"}
    old = saved["data"]
    since = old.get("enriched_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(saved["updated_at"]))
    changes = diff_profiles(old, new)
    if changes:
        new["last_changes"] = {"since": since, "at": new["enriched_at"], "changes": changes}
        folder = ws.root / "changes"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / f"{domain}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(new["last_changes"], ensure_ascii=False) + "\n")
    elif old.get("last_changes"):
        new["last_changes"] = old["last_changes"]  # still the latest thing we know changed
    ws.upsert_account(domain, new["name"], new)
    return {"domain": domain, "name": new["name"], "changed": bool(changes), "since": since, "changes": changes,
            "next": "score_company to re-score; outreach_hooks turns recent changes into openers" if changes else
                    "nothing changed since the last look"}


# ---------------------------------------------------------------------- scoring
def _contains(text: str, term: str) -> bool:
    """Whole-word match that tolerates a plural/singular difference ("payment" ~ "payments")."""
    t = term.lower().strip()
    base = t[:-1] if len(t) > 3 and t.endswith("s") and not t.endswith("ss") else t
    return re.search(rf"(?<![a-z0-9]){re.escape(base)}(?:s|es)?(?![a-z0-9])", text) is not None


NEUTRAL = 0.5  # unknown data: a verified match beats it, a verified mismatch scores below it


def score_company(profile: dict, icp: ICP) -> dict:
    if not profile.get("ok", True):
        # Not a score of zero: we know nothing about a company whose site could not be read.
        return {"ok": False, "domain": profile.get("domain"),
                "error": f"not scored, enrichment failed: {profile.get('error') or 'unknown error'}"}
    corpus = " ".join([
        profile.get("title", ""), profile.get("description", ""), " ".join(profile.get("headings", [])),
        profile.get("text_sample", ""), profile.get("about_sample", ""),
    ]).lower()
    tech_names = {t["name"].lower() for t in profile.get("tech", [])}
    comps: dict[str, float] = {}
    reasons: list[str] = []
    missing: list[str] = []
    disqualified: list[str] = []

    if icp.keywords:
        hits = [k for k in icp.keywords if _contains(corpus, k)]
        comps["keywords"] = min(1.0, len(hits) / max(1, min(3, len(icp.keywords))))
        reasons.append(f"keywords matched: {hits}" if hits else "no ICP keywords found on site")
    neg = [k for k in icp.negative_keywords if _contains(corpus, k)]
    if neg:
        disqualified.append(f"negative keywords: {neg}")

    if icp.tech_any:
        hits = [t for t in icp.tech_any if t.lower() in tech_names]
        comps["tech"] = 1.0 if hits else 0.0
        reasons.append(f"uses {hits}" if hits else f"none of {icp.tech_any} detected")
    bad_tech = [t for t in icp.tech_none if t.lower() in tech_names]
    if bad_tech:
        disqualified.append(f"uses excluded tech {bad_tech}")

    if icp.countries:
        hints = set(profile.get("country_hints") or [])
        wanted = {c.upper() for c in icp.countries}
        if "US" in wanted or "CA" in wanted:
            wanted.add("US/CA")
        if hints:
            comps["geo"] = 1.0 if hints & wanted else 0.0
            reasons.append(f"location hints {profile.get('country_hints')}")
        else:
            comps["geo"] = NEUTRAL
            missing.append("location")

    if icp.min_employees or icp.max_employees:
        emp = profile.get("employees")
        if emp:
            lo, hi = emp.get("min") or emp.get("max"), emp.get("max") or emp.get("min")
            ok = (icp.min_employees is None or hi >= icp.min_employees) and (icp.max_employees is None or lo <= icp.max_employees)
            comps["size"] = 1.0 if ok else 0.0
            where = f" ({emp['source']}{', ' + emp['as_of'] if emp.get('as_of') else ''})" if emp.get("source") else ""
            reasons.append(f"employees {lo if lo == hi else f'{lo}-{hi}'}{where}")
        else:
            comps["size"] = NEUTRAL
            missing.append("employee count")

    if icp.require_pages:
        have = [p for p in icp.require_pages if p in (profile.get("pages") or {})]
        comps["pages"] = len(have) / len(icp.require_pages)
        reasons.append(f"has pages {have}")

    hiring = profile.get("hiring")
    if icp.hiring_departments:
        if hiring and hiring.get("ats"):  # a job board was read, so the count is a fact (even when zero)
            by = hiring.get("by_department", {})
            n = sum(v for k, v in by.items() if any(d.lower() in k for d in icp.hiring_departments))
            comps["hiring"] = min(1.0, n / 5)
            guessed = "" if hiring.get("board_verified", True) else ", board matched by a guessed token"
            reasons.append(f"{n} open roles in {icp.hiring_departments} ({hiring.get('open_roles')} total{guessed})")
        else:  # no board found: the company may hire through another ATS
            comps["hiring"] = NEUTRAL
            missing.append("hiring data")

    if icp.gtm_motion:
        motion = profile.get("gtm_motion") or []
        if "unknown" not in motion:
            comps["gtm"] = 1.0 if icp.gtm_motion in motion else 0.3
            reasons.append(f"GTM motion {motion}")

    weights = {**{"gtm": 0.1}, **icp.weights}
    total_w = sum(weights.get(k, 0.1) for k in comps)
    score = round(100 * sum(weights.get(k, 0.1) * v for k, v in comps.items()) / total_w) if total_w else 0
    tier = "X" if disqualified else "A" if score >= 75 else "B" if score >= 55 else "C" if score >= 35 else "D"
    result = {
        "domain": profile.get("domain"),
        "name": profile.get("name"),
        "score": score,
        "tier": tier,
        "components": {k: round(v, 2) for k, v in comps.items()},
        "reasons": reasons,
        "disqualified": disqualified,
        "missing_data": missing,
        "signals": (hiring or {}).get("signals", []),
    }
    try:
        Workspace(get_settings().workspace).upsert_account(
            profile["domain"], profile.get("name") or profile["domain"], profile, score=score, tier=tier)
    except (KeyError, OSError):
        pass
    return result


# ---------------------------------------------------------------------- discovery + export
_INSTITUTION_SUFFIX = (".gov", ".edu", ".mil", ".int", ".ac.in", ".gov.in", ".nic.in", ".gov.uk", ".ac.uk", ".edu.au")
_ARTICLE_PATH = re.compile(r"/(blog|blogs|news|articles?|insights|resources|stories|post|posts|guides?|learn|"
                           r"top-|best-|list-|20\d\d/)", re.I)
_LIST_TITLE = re.compile(r"\b(top|best)\s+\d+|\b\d+\s+(best|top|leading)\b|\b(list of|companies in|startups in|"
                         r"companies to watch|startups to watch|alternatives|vendors|providers)\b", re.I)


def _result_kind(url: str, title: str) -> str:
    """'company' (a site's own page), 'list' (an article naming companies) or 'skip' (institutions)."""
    host = urlsplit(url).netloc.lower()
    if host.endswith(_INSTITUTION_SUFFIX) or ".gov." in host:
        return "skip"
    path = urlsplit(url).path
    if _LIST_TITLE.search(title or "") or _ARTICLE_PATH.search(path) or path.count("/") >= 3:
        return "list"
    return "company"


def _companies_in_list(url: str, max_links: int = 25) -> list[tuple[str, str]]:
    """Outbound company links from a list article: (domain, anchor text), in page order."""
    resp = fetcher().get(url)
    if not resp.ok:
        return []
    page = parse_html(resp.text, resp.url)
    own = root_domain(resp.url)
    out: dict[str, str] = {}
    for link, text in page.links:
        dom = root_domain(link)
        if not dom or dom == own or "." not in dom or _not_a_company(dom, NON_COMPANY_DOMAINS):
            continue
        parts = urlsplit(link)
        if parts.netloc.lower().endswith(_INSTITUTION_SUFFIX) or _ARTICLE_PATH.search(parts.path) \
                or _SHARE_PATH.search(parts.path + "?" + parts.query):
            continue
        if not text.strip() or len(text.split()) > 6:  # icons/share buttons, or citation sentences
            continue
        if len([seg for seg in parts.path.split("/") if seg]) > 1:  # deep links are docs/articles, not a company
            continue
        out.setdefault(dom, text)
        if len(out) >= max_links:
            break
    return list(out.items())


def discover_companies(query: str, sources: list[str] | None = None, limit: int = 20,
                       exclude_domains: list[str] | None = None, expand_lists: bool = True) -> dict:
    sr = search(query, sources or ["web", "hackernews", "github"], limit=min(20, max(limit, 8)))
    excluded = {root_domain(d) for d in (exclude_domains or [])}
    skip = NON_COMPANY_DOMAINS | excluded
    seen: dict[str, dict] = {}
    lists: list[dict] = []
    for r in sr["results"]:
        url = (r.get("extra") or {}).get("homepage") or r["url"]
        dom = root_domain(url)
        # A publisher's dated URL looks like an article either way; only a list-style title earns a read.
        if dom in LIST_PUBLISHERS and dom not in excluded and _LIST_TITLE.search(r.get("title") or ""):
            lists.append({"url": r["url"], "title": r.get("title", "")[:120]})
            continue
        if not dom or "." not in dom or dom in seen or _not_a_company(dom, skip):
            continue
        extra = r.get("extra") or {}
        if r.get("source") == "github" and (extra.get("stars") or 0) < MIN_GITHUB_STARS:
            continue
        kind = "company" if extra.get("homepage") else _result_kind(r["url"], r.get("title", ""))
        if kind == "skip":
            continue
        if kind == "list":
            lists.append({"url": r["url"], "title": r.get("title", "")[:120]})
            continue
        seen[dom] = {"domain": dom, "name_hint": r.get("title", "")[:100], "found_via": r.get("source"),
                     "evidence": {"url": r["url"], "snippet": (r.get("snippet") or "")[:240]}}
    if expand_lists:
        for lst in lists[:3]:
            if len(seen) >= limit:
                break
            for dom, text in _companies_in_list(lst["url"]):
                if dom in seen or _not_a_company(dom, skip):
                    continue
                seen[dom] = {"domain": dom, "name_hint": text[:100], "found_via": "list",
                             "evidence": {"url": lst["url"], "snippet": f"listed in: {lst['title']}"}}
                if len(seen) >= limit:
                    break
    return {"query": query, "candidates": list(seen.values())[:limit], "lists_read": lists[:3] if expand_lists else [],
            "lists_found": lists, "search_errors": sr["errors"],
            "next": "enrich_company(domain) for promising candidates, then score_company"}


def qualify_accounts(icp: ICP, query: str | None = None, domains: list[str] | None = None, limit: int = 10,
                     exclude_domains: list[str] | None = None) -> dict:
    """The whole lead pipeline in one call: discover (when a query is given), enrich what the workspace
    does not have yet (in parallel), score, and return compact ranked rows."""
    if not query and not domains:
        return {"ok": False, "error": "give a query to search for, domains to qualify, or both"}
    excluded = {root_domain(d) for d in (exclude_domains or [])}
    targets: dict[str, dict] = {}
    for d in domains or []:
        dom = root_domain(d)
        if dom and dom not in excluded:
            targets.setdefault(dom, {"found_via": "given"})
    search_errors: dict = {}
    if query and len(targets) < limit:
        found = discover_companies(query, limit=limit, exclude_domains=[*excluded, *targets])
        search_errors = found["search_errors"]
        for c in found["candidates"]:
            targets.setdefault(c["domain"], {"found_via": c["found_via"], "evidence": c["evidence"]["url"]})
    names = list(targets)[:limit]

    def profile_of(dom: str) -> dict:
        saved = Workspace(get_settings().workspace).get_account(dom)
        return saved["data"] if saved else enrich_company(dom)

    with ThreadPoolExecutor(max_workers=max(1, get_settings().max_parallel)) as pool:
        profiles = list(pool.map(profile_of, names))

    rows, unreachable = [], []
    for dom, profile in zip(names, profiles):
        if not profile.get("ok", True):
            unreachable.append({"domain": dom, "error": profile.get("error") or "enrichment failed"})
            continue
        s = score_company(profile, icp)
        rows.append({"domain": dom, "name": s["name"], "score": s["score"], "tier": s["tier"], "reasons": s["reasons"],
                     "missing_data": s["missing_data"], "signals": s["signals"], "disqualified": s["disqualified"],
                     **targets[dom]})
    rows.sort(key=lambda r: (bool(r["disqualified"]), -r["score"]))
    if not rows and (unreachable or search_errors):
        return {"ok": False, "error": "no account could be qualified", "unreachable": unreachable,
                "search_errors": search_errors}
    return {"query": query, "count": len(rows), "accounts": rows, "unreachable": unreachable,
            "search_errors": search_errors,
            "next": "outreach_hooks / outreach_sequence for the top accounts; export_accounts for a CSV"}


EXPORT_COLUMNS = ["domain", "name", "score", "tier", "country", "employees", "gtm_motion", "open_roles",
                  "hiring_signals", "tech", "linkedin", "role_emails", "url", "description"]


def export_accounts(min_score: float = 0, fmt: str = "csv", path: str | None = None) -> dict:
    ws = Workspace(get_settings().workspace)
    rows = []
    for acc in ws.list_accounts(limit=10_000):
        if (acc.get("score") or 0) < min_score:
            continue
        full = ws.get_account(acc["domain"]) or {}
        p = full.get("data", {})
        emp = p.get("employees") or {}
        rows.append({
            "domain": acc["domain"], "name": acc["name"], "score": acc.get("score"), "tier": acc.get("tier"),
            "country": ",".join(p.get("country_hints") or []),
            "employees": (str(emp.get("min")) if emp.get("min") == emp.get("max") else
                          f"{emp.get('min')}-{emp.get('max')}") if emp else "",
            "gtm_motion": ",".join(p.get("gtm_motion") or []),
            "open_roles": (p.get("hiring") or {}).get("open_roles", ""),
            "hiring_signals": "; ".join((p.get("hiring") or {}).get("signals", [])),
            "tech": ", ".join(t["name"] for t in p.get("tech", [])),
            "linkedin": (p.get("socials") or {}).get("linkedin", ""),
            "role_emails": ", ".join(p.get("role_emails") or []),
            "url": p.get("url", ""), "description": (p.get("description") or "")[:300],
        })
    out_path = path or str(ws.root / f"accounts.{fmt}")
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=EXPORT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
        with open(out_path, "w", newline="", encoding="utf-8") as fh:
            fh.write(buf.getvalue())
    else:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, indent=2, ensure_ascii=False)
    return {"path": out_path, "rows": len(rows)}


HUBSPOT_API = "https://api.hubapi.com/crm/v3/objects/companies"


def _hubspot_find(client, domain: str) -> str | None:
    """Record id of the HubSpot company with this domain, if any (domain is HubSpot's de-dup key)."""
    r = client.post(f"{HUBSPOT_API}/search", json={
        "filterGroups": [{"filters": [{"propertyName": "domain", "operator": "EQ", "value": domain}]}],
        "properties": ["domain", "name"], "sorts": [], "limit": 1, "after": "0"})
    if r.status_code >= 300:
        raise RuntimeError(f"search failed: HTTP {r.status_code} {r.text[:200]}")
    results = r.json().get("results") or []
    return str(results[0]["id"]) if results else None


def push_to_hubspot(domains: list[str], *, client=None) -> dict:
    """Upsert enriched companies into HubSpot (CRM v3): update the record with the same domain if one
    exists, otherwise create it. Requires HUBSPOT_ACCESS_TOKEN (private app token with
    crm.objects.companies.read and .write). HubSpot's search index lags a few seconds behind writes,
    so a company created moments ago by another process may not be found yet."""
    import httpx

    token = get_settings().hubspot_token
    if not token:
        return {"ok": False, "error": "HUBSPOT_ACCESS_TOKEN not set"}
    ws = Workspace(get_settings().workspace)
    own = client is None
    client = client or httpx.Client(timeout=20)
    client.headers["Authorization"] = f"Bearer {token}"
    results = []
    try:
        for d in dict.fromkeys(root_domain(x) for x in domains):  # de-dup, keep order
            acc = ws.get_account(d)
            if not acc:
                results.append({"domain": d, "ok": False, "error": "not enriched yet"})
                continue
            props = {"name": acc["name"], "domain": acc["domain"],
                     "description": (acc["data"].get("description") or "")[:1000]}
            try:
                existing = _hubspot_find(client, acc["domain"])
                if existing:
                    r = client.patch(f"{HUBSPOT_API}/{existing}", json={"properties": props})
                else:
                    r = client.post(HUBSPOT_API, json={"properties": props})
            except (httpx.HTTPError, RuntimeError, ValueError) as e:
                results.append({"domain": d, "ok": False, "error": str(e)[:300]})
                continue
            ok = r.status_code < 300
            results.append({"domain": d, "ok": ok, "status": r.status_code,
                            "action": "updated" if existing else "created",
                            **({"id": r.json().get("id")} if ok else {"error": r.text[:200]})})
    finally:
        if own:
            client.close()
    failed = [r["domain"] for r in results if not r["ok"]]
    if failed:
        return {"ok": False, "error": f"{len(failed)} of {len(results)} pushes failed: {', '.join(failed)}",
                "results": results}
    return {"ok": True, "results": results}
