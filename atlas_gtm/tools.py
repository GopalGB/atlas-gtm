"""The agent-facing tool catalog. Zero LLM tokens: every tool here is deterministic code.

Descriptions are written for AI agents: what the tool does, when to use it, and what to call
next. Outputs are compact JSON (bounded with limit / max_chars) to save the caller's context.
"""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Literal

from . import __version__
from . import hubspot as _hubspot
from . import leads as _leads
from . import outreach as _outreach
from . import render as _render
from . import research as _research
from . import seo as _seo
from .config import get_settings
from .credibility import score_source
from .extract import page_from_response, parse_html, truncate
from .http import fetcher
from .leads import ICP, root_domain
from .outreach import Offer
from .registry import ToolFailure, tool
from .search import configured_web_provider
from .search import search as _search
from .store import Workspace
from .techstack import detect


def _ws() -> Workspace:
    return Workspace(get_settings().workspace)


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def _profile(domain: str) -> dict:
    """The saved enrichment for a company, enriching it first if needed. A site that cannot be read
    is a failure for the calling tool: there is nothing to score or to write about."""
    acc = _ws().get_account(root_domain(domain))
    profile = acc["data"] if acc else _leads.enrich_company(domain)
    if not profile.get("ok", True):
        raise ToolFailure(profile.get("error") or "enrichment failed", domain=profile.get("domain"))
    return profile


def _searched(out: dict) -> dict:
    """A search where every source errored is a failed call, not an empty market."""
    errors = out.get("errors") or {}
    if not out["results"] and errors and all(name in errors for name in out.get("sources_used", [])):
        first = next(iter(errors.values()))
        raise ToolFailure(first if len(errors) == 1 else f"all {len(errors)} search sources failed", errors=errors)
    return out


# =============================================================================== research
@tool("research")
def web_search(query: str, sources: list[str] | None = None, limit: int = 8) -> dict:
    """Search multiple sources in parallel and return de-duplicated results (title, url, snippet, date).

    Sources: 'web' (your configured SearXNG/Brave/Tavily/Serper), 'news' (Google News, falls back to
    GDELT), 'gdelt', 'hackernews' (by relevance), 'hackernews_recent' (newest stories first), 'github', 'openalex', 'arxiv', 'crossref', 'wikipedia', 'sec' (US filings),
    or groups 'academic', 'market', 'dev'.
    If your agent already has its own web search, use it and pass the URLs to research_gather instead.

    Args:
        query: What to search for.
        sources: Source names or groups. Default ['web', 'news'].
        limit: Max results per source (1-20).
    """
    return _searched(_search(query, sources, max(1, min(limit, 20))))


@tool("research")
def fetch_page(url: str, max_chars: int = 6000, format: Literal["markdown", "text"] = "markdown",
               include_links: bool = False) -> dict:
    """Fetch a web page or PDF (robots.txt respected, cached 24h) and return clean readable content plus metadata.

    Args:
        url: Page or PDF URL.
        max_chars: Truncate content to this many characters to save context.
        format: 'markdown' keeps headings/lists; 'text' is plain.
        include_links: Also return up to 40 links found on the page.
    """
    resp = _render.get(url)
    if not resp.ok:
        return {"url": url, "ok": False, "error": resp.error}
    page, reason = page_from_response(resp)
    if page is None:
        return {"url": resp.url, "ok": False, "error": reason}
    out = {
        "url": resp.url,
        "ok": True,
        "title": page.title,
        "description": page.description,
        "published": page.published or None,
        "word_count": page.word_count,
        "credibility": dict(zip(("score", "tier"), score_source(resp.url))),
        "content": truncate(page.markdown if format == "markdown" else page.text, max_chars),
    }
    meta = resp.meta or {}
    if "pages" in meta:  # PDF
        out["pdf_pages"], out["pdf_pages_read"] = meta.get("pages"), meta.get("pages_read")
    elif meta.get("rendered"):
        out["rendered"] = True  # read with the headless browser (ATLAS_RENDER)
    elif page.word_count < 40:
        out["note"] = ("very little text: the page may be rendered by JavaScript or sit behind a login"
                       + ("" if _render.mode() != "off" else " (set ATLAS_RENDER=js to read such pages with a browser)"))
    if include_links:
        out["links"] = [{"url": u, "text": t} for u, t in page.links[:40]]
    return out


@tool("research")
def research_gather(question: str, urls: list[str] | None = None, sources: list[str] | None = None,
                    max_sources: int = 8, quotes_per_source: int = 3, ledger_id: str | None = None,
                    focus_terms: list[str] | None = None) -> dict:
    """Build a citation-ready evidence ledger: fetch sources (web pages or PDFs), extract the most relevant VERBATIM sentences.

    Every quote is copied exactly from a fetched page and tagged with a source id + credibility tier, so
    anything you write on top of it can be cited as [source_id] and audited. Call repeatedly with the
    same ledger_id to add follow-up questions or more URLs. Reports corroboration across sources and
    possible numeric conflicts.

    Args:
        question: The research question (drives sentence ranking).
        urls: URLs to read (e.g. from your own web search). If omitted, Atlas searches `sources`.
        sources: Search sources when urls is omitted. Default ['web', 'news', 'wikipedia'].
        max_sources: Max pages to fetch.
        quotes_per_source: Max quotes kept per page.
        ledger_id: Existing ledger to extend.
        focus_terms: Extra terms to weight (entities, metrics, synonyms). Use them when a page comes back
            under no_quotes.
    """
    return _research.gather(question, urls, sources, max(1, min(max_sources, 20)),
                            max(1, min(quotes_per_source, 8)), ledger_id, focus_terms)


@tool("research", network=False)
def research_ledger(ledger_id: str, max_evidence: int = 60) -> dict:
    """Read back an evidence ledger (sources + quotes) created by research_gather.

    Args:
        ledger_id: Ledger id returned by research_gather.
        max_evidence: Max quotes to return.
    """
    d = _research.Ledger.load(ledger_id).to_dict()
    d["evidence"] = d["evidence"][:max_evidence]
    return d


@tool("research", network=False)
def research_verify_claims(claims: list[str], ledger_id: str) -> dict:
    """Check claims against the ledger's verbatim quotes (lexical overlap + number matching, no LLM).

    Returns supported / partial / unsupported per claim with the closest quote. Use it before you
    present findings; rewrite or drop anything 'unsupported'.

    Args:
        claims: Sentences you intend to state as fact.
        ledger_id: Ledger to check against.
    """
    return _research.verify_claims(claims, ledger_id)


@tool("research", network=False)
def research_check_citations(markdown: str, ledger_id: str) -> dict:
    """Audit a markdown draft that cites sources as [n]: flags unknown ids, sentences not supported by
    the sources they cite, and uncited sentences containing figures.

    Args:
        markdown: Your draft, citing ledger source ids like [1] or [2, 5].
        ledger_id: Ledger the ids refer to.
    """
    return _research.check_citations(markdown, ledger_id)


@tool("research", network=False)
def research_build_report(title: str, markdown: str, ledger_id: str) -> dict:
    """Finalize a cited report: removes invalid [n] markers, appends a bibliography with credibility tiers
    and a citation audit, and saves it to the workspace. Returns the file path and audit.

    Args:
        title: Report title.
        markdown: Report body citing ledger source ids as [n].
        ledger_id: Ledger the ids refer to.
    """
    return _research.build_report(title, markdown, ledger_id)


@tool("research", network=False)
def source_credibility(urls: list[str]) -> dict:
    """Score sources by domain tier (official/government, academic, tier-1 news, industry research,
    reference, general web, community). Transparent heuristic - use it to weigh conflicting evidence.

    Args:
        urls: URLs to score.
    """
    return {"sources": [{"url": u, **dict(zip(("score", "tier"), score_source(u)))} for u in urls]}


# =============================================================================== leads
@tool("leads")
def discover_companies(query: str, sources: list[str] | None = None, limit: int = 20,
                       exclude_domains: list[str] | None = None, expand_lists: bool = True) -> dict:
    """Find candidate company domains for a market/ICP query. Company sites in the results become candidates;
    "top 10 X companies"-style articles are read and the companies they link to are added (with the list as
    evidence); media, social, directories and government/education sites are skipped.

    Example query: 'fraud detection API for fintech startups India'. Follow with enrich_company.

    Args:
        query: Market / category / ICP description to search for.
        sources: Default ['web', 'hackernews', 'github'].
        limit: Max candidate domains.
        exclude_domains: Domains to skip (existing customers, competitors).
        expand_lists: Read up to 3 list articles from the results and extract the companies they link to.
    """
    out = _leads.discover_companies(query, sources, max(1, min(limit, 50)), exclude_domains, expand_lists)
    if not out["candidates"] and not out["lists_found"] and out["search_errors"]:
        raise ToolFailure("no candidates found, and some search sources failed", search_errors=out["search_errors"])
    return out


@tool("leads")
def enrich_company(domain: str, max_pages: int = 4, include_hiring: bool = True,
                   include_firmographics: bool = True) -> dict:
    """Build a company profile from its own website + public job boards: name, description, location hints,
    employee count (from the site, else Wikidata), GTM motion (sales-led / product-led), pricing signals,
    tech stack, key pages, socials, role-based emails, and hiring signals. Saved to the workspace for
    scoring/export.

    Args:
        domain: Company domain or URL, e.g. 'acme.com'.
        max_pages: Extra pages to read (about, pricing, careers, customers).
        include_hiring: Read the company's public job board for open roles (nine ATS systems).
        include_firmographics: Look the company up in Wikidata (by official website) for headcount,
            headquarters country and founding year. Only notable companies are there.
    """
    return _leads.enrich_company(domain, max(0, min(max_pages, 6)), include_hiring,
                                 include_firmographics=include_firmographics)


@tool("leads")
def hiring_signals(domain: str) -> dict:
    """Open roles by department from the company's public job board (Greenhouse, Lever, Ashby, Workable,
    SmartRecruiters, Recruitee, Personio, BambooHR, Workday), plus derived buying signals
    (e.g. 'scaling sales team', 'hiring RevOps'). `ats: null` means no board was found: hiring is unknown.

    Args:
        domain: Company domain.
    """
    f = fetcher()
    home = f.get(f"https://{root_domain(domain)}")
    html, company = (home.text, "") if home.ok else ("", "")
    if home.ok:  # ATS links usually live on the careers page
        page = parse_html(home.text, home.url)
        company = _leads.company_name(page, root_domain(domain))
        careers = _leads._find_pages(page).get("careers")
        if careers and (resp := f.get(careers)).ok:
            html += "\n" + resp.text
    return _leads.hiring_signals(domain, html_hint=html, company=company)


@tool("leads")
def detect_tech_stack(url: str) -> dict:
    """Detect technologies a site uses (analytics, CRM/marketing automation, chat, CMS, payments, CDN, ATS,
    ABM tools...) from its HTML and headers. Good for technographic targeting.

    Args:
        url: Site URL or domain.
    """
    resp = fetcher().get(url if "//" in url else f"https://{url}")
    if not resp.ok:
        return {"url": url, "ok": False, "error": resp.error}
    page = parse_html(resp.text, resp.url)
    return {"url": resp.url, "ok": True, "tech": detect(resp.text, resp.headers, page.generator)}


@tool("leads")
def score_company(domain: str, icp: ICP) -> dict:
    """Score a company against an ICP with transparent rules (0-100, tier A/B/C/D, X = disqualified),
    listing reasons and missing data. Uses the saved enrichment, enriching first if needed.

    Args:
        domain: Company domain.
        icp: Ideal customer profile (keywords, tech_any, tech_none, countries, employee range,
            require_pages, hiring_departments, gtm_motion, weights).
    """
    return _leads.score_company(_profile(domain), icp)


@tool("leads", network=False)
def score_accounts(icp: ICP, domains: list[str] | None = None) -> dict:
    """Re-score already-enriched accounts in the workspace against an ICP (offline, instant). Returns a ranked list.

    Args:
        icp: Ideal customer profile.
        domains: Limit to these domains (default: all enriched accounts).
    """
    ws = _ws()
    targets = [root_domain(d) for d in domains] if domains else [a["domain"] for a in ws.list_accounts(10_000)]
    scored, not_enriched = [], []
    for d in dict.fromkeys(targets):
        acc = ws.get_account(d)
        if not acc:
            not_enriched.append(d)
            continue
        r = _leads.score_company(acc["data"], icp)
        scored.append({k: r[k] for k in ("domain", "name", "score", "tier", "reasons", "disqualified", "missing_data")})
    scored.sort(key=lambda r: r["score"], reverse=True)
    out = {"count": len(scored), "accounts": scored}
    if not_enriched:
        out["not_enriched"] = not_enriched  # call enrich_company (or score_company) for these first
    return out


@tool("leads")
def qualify_accounts(icp: ICP, query: str | None = None, domains: list[str] | None = None, limit: int = 10,
                     exclude_domains: list[str] | None = None) -> dict:
    """The lead pipeline in one call: find companies for a market query and/or take the domains you give,
    enrich each (in parallel, reusing saved accounts), score against the ICP, and return ranked rows with
    reasons, missing data and signals. Sites that could not be read are listed under `unreachable`, never
    scored. Use this instead of calling discover, enrich and score one domain at a time.

    Args:
        icp: Ideal customer profile to score against.
        query: Market / category to search for, e.g. 'fraud detection API for fintech India'.
        domains: Company domains to qualify (with or without a query).
        limit: Max accounts to qualify (1-25). Each new account costs a few page fetches.
        exclude_domains: Domains to skip (existing customers, competitors).
    """
    return _leads.qualify_accounts(icp, query, domains, max(1, min(limit, 25)), exclude_domains)


@tool("leads", network=False)
def list_accounts(min_score: float = 0, limit: int = 50) -> dict:
    """List enriched accounts saved in the workspace (CRM-lite), highest score first.

    Args:
        min_score: Only accounts with at least this score.
        limit: Max rows.
    """
    rows = [a for a in _ws().list_accounts(limit=10_000) if (a.get("score") or 0) >= min_score]
    rows = [{**a, "updated_at": _iso(a["updated_at"])} for a in rows[:max(1, limit)]]
    return {"count": len(rows), "accounts": rows}


@tool("leads", network=False)
def export_accounts(min_score: float = 0, format: Literal["csv", "json"] = "csv", path: str | None = None) -> dict:
    """Export enriched/scored accounts to CSV or JSON (for CRM import or spreadsheets).

    Args:
        min_score: Only export accounts with at least this score.
        format: 'csv' or 'json'.
        path: Output path (default: workspace/accounts.<format>).
    """
    return _leads.export_accounts(min_score, format, path)


@tool("leads", side_effects=True)
def crm_push_hubspot(domains: list[str]) -> dict:
    """Upsert enriched accounts into HubSpot companies: updates the company with the same domain, else creates
    one (needs HUBSPOT_ACCESS_TOKEN). On an existing company only empty standard fields are filled; the ICP
    score, tier, signals, open roles and tech stack go to atlas_* properties. Ask the user before calling.

    Args:
        domains: Enriched account domains to push.
    """
    return _hubspot.push(domains)


@tool("leads")
def account_changes(domain: str) -> dict:
    """Read a company again and report what changed since the last enrichment: open roles by department,
    technologies added or dropped, pricing, key pages, messaging. The first call saves the baseline. Run it
    on a schedule for your target accounts: changes are trigger events, and outreach_hooks uses fresh ones.

    Args:
        domain: Company domain.
    """
    return _leads.account_changes(domain)


# =============================================================================== sales
@tool("sales")
def company_news(company: str, limit: int = 8, max_age_days: int = 365) -> dict:
    """Recent news and Hacker News stories about a company, newest first - trigger events (funding, launches,
    hires, layoffs). Items older than max_age_days are dropped; undated items are kept and marked.

    Args:
        company: Company name (quotes are added automatically).
        limit: Max results per source.
        max_age_days: Drop items older than this many days (0 = keep everything).
    """
    out = _searched(_search(f'"{company}"', ["news", "hackernews_recent"], max(1, min(limit, 20))))
    return _recent_first(out, max_age_days)


def _recent_first(out: dict, max_age_days: int) -> dict:
    now = datetime.now(timezone.utc)
    kept, dropped = [], 0
    for r in out["results"]:
        when = _parse_date(r.get("published"))
        r["age_days"] = (now - when).days if when else None
        if max_age_days and when and r["age_days"] > max_age_days:
            dropped += 1
            continue
        kept.append(r)
    kept.sort(key=lambda r: (r["age_days"] is None, r["age_days"] if r["age_days"] is not None else 0))
    return {**out, "results": kept, "dropped_as_old": dropped}


def _parse_date(value) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            when = parsedate_to_datetime(text)  # RSS pubDate
        except (TypeError, ValueError):
            return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


@tool("sales")
def outreach_hooks(domain: str, include_news: bool = True) -> dict:
    """Evidence-backed personalization hooks for a company (hiring, tech stack, pricing model, news),
    each with where it came from. Enriches the company first if needed.

    Args:
        domain: Company domain.
        include_news: Also look up recent news headlines.
    """
    profile = _profile(domain)
    out: dict = {"domain": profile.get("domain")}
    news = None
    if include_news:
        name = _outreach.display_name(profile.get("name") or "") or profile["domain"]
        found = _recent_first(_search(f'"{name}"', ["news"], 5), 365)
        news = found["results"]
        if found["errors"]:
            out["news_errors"] = found["errors"]  # no news hooks because the lookup failed, not because it is quiet
    out["hooks"] = _outreach.personalization_hooks(profile, news)
    return out


@tool("sales")
def outreach_sequence(domain: str, offer: Offer, sequence: Literal["cold_4_step", "trigger_based", "linkedin_connect"] = "cold_4_step",
                      first_name: str = "", segment: str = "", pain: str = "") -> dict:
    """Draft a multi-step outreach sequence for an account from templates + evidence-backed hooks, with a lint
    score per email. Drafts only (nothing is sent) - refine the wording with your own model if you like.

    Args:
        domain: Target company domain.
        offer: What you sell (product, value_prop, proof_point, cta, sender_name, sender_company, optional pain).
        sequence: Template: 'cold_4_step', 'trigger_based' or 'linkedin_connect'.
        first_name: Prospect first name (left as a merge field if empty).
        segment: How you describe their segment, e.g. 'fintech'.
        pain: The pain your product solves, in their words.
    """
    return _outreach.build_sequence(_profile(domain), offer, sequence, first_name, segment, pain)


@tool("sales", network=False)
def lint_email(subject: str, body: str, kind: Literal["cold", "followup", "nurture"] = "cold") -> dict:
    """Score an email draft for deliverability and reply-rate basics: length, spam triggers, links, unfilled
    merge fields, you-vs-we focus, CTA, caps; plus compliance reminders.

    Args:
        subject: Subject line.
        body: Email body.
        kind: 'cold' (first touch), 'followup' (shorter is fine) or 'nurture' (no length check).
    """
    return _outreach.lint_email(subject, body, kind)


# =============================================================================== marketing
@tool("marketing")
def seo_audit(url: str, keyword: str | None = None) -> dict:
    """On-page SEO audit: title/description, headings, word count, readability, structured data, links,
    alt text, keyword placement and density, top terms; prioritized issues with fixes.

    Args:
        url: Page to audit.
        keyword: Target keyword to check placement for.
    """
    return _seo.seo_audit(url, keyword)


@tool("marketing")
def content_gap(target_url: str, competitor_urls: list[str], min_share: float = 0.5) -> dict:
    """Find terms/topics that most competitor pages cover but the target page doesn't, plus their H2 outlines.

    Args:
        target_url: Your page.
        competitor_urls: Competing pages for the same topic (2-6 works best).
        min_share: Fraction of competitors that must use a term for it to count as a gap.
    """
    return _seo.content_gap(target_url, competitor_urls[:8], min_share)


@tool("marketing")
def serp_snapshot(query: str, limit: int = 10) -> dict:
    """Who ranks for a query right now (needs a configured web search provider) and common title terms.

    Args:
        query: Search query / keyword.
        limit: Results to return.
    """
    return _seo.serp_snapshot(query, max(1, min(limit, 20)))


@tool("marketing")
def watch_page(url: str) -> dict:
    """Snapshot a page and report what changed since the last snapshot (e.g. competitor pricing or messaging).
    Call it on a schedule to monitor competitors.

    Args:
        url: Page to monitor.
    """
    return _seo.watch_page(url)


# =============================================================================== workspace
@tool("workspace", network=False)
def save_note(title: str, content: str, kind: str = "note") -> dict:
    """Save text (notes, drafts, briefs, plans) to the workspace so it persists across sessions.

    Args:
        title: Artifact title.
        content: Markdown or text content.
        kind: Free-form type, e.g. 'note', 'brief', 'battlecard', 'campaign'.
    """
    path = _ws().save_artifact(None, kind, title, content)
    return {"path": str(path)}


@tool("workspace", network=False)
def list_artifacts(limit: int = 50) -> dict:
    """List saved artifacts (notes, reports) in the workspace.

    Args:
        limit: Max rows.
    """
    rows = _ws().list_artifacts()[:max(1, limit)]
    return {"artifacts": [{**a, "created_at": _iso(a["created_at"])} for a in rows]}


@tool("workspace", network=False)
def atlas_status() -> dict:
    """What's configured: web search provider, optional keys, workspace location, and tips. Call this first."""
    s = get_settings()
    web = configured_web_provider(s)
    ledgers = s.workspace / "ledgers"
    return {
        "version": __version__,
        "workspace": str(s.workspace.resolve()),
        # counted without creating the workspace: status should not leave files behind
        "saved": {"accounts": len(_ws().list_accounts(100_000)) if (s.workspace / "atlas.db").is_file() else 0,
                  "ledgers": len(list(ledgers.glob("*.json"))) if ledgers.is_dir() else 0},
        "web_search_provider": web,
        "keyless_sources": ["news", "gdelt", "hackernews", "hackernews_recent", "github", "openalex", "arxiv",
                            "crossref", "wikipedia"],
        "sec_enabled": bool(s.sec_contact),
        "hubspot_enabled": bool(s.hubspot_token),
        "respect_robots": s.respect_robots,
        "browser_rendering": _render.mode() if _render.mode() == "off" or _render.installed()
        else f"{_render.mode()} (but Playwright is not installed)",
        "tips": [
            "Zero tokens are spent by these tools; your own model does the reasoning.",
            "No web provider? Use your own search tool and pass URLs to research_gather / fetch_page."
            if not web else f"General web search via {web}.",
            "Research flow: research_gather -> write with [source_id] citations -> research_check_citations -> research_build_report.",
            "Lead flow: qualify_accounts does discover -> enrich -> score in one call; then outreach_sequence, export_accounts.",
        ],
    }
