import csv

from atlas_gtm import leads
from atlas_gtm.leads import ICP, root_domain


def test_root_domain():
    assert root_domain("https://blog.acme.co.uk/post") == "acme.co.uk"
    assert root_domain("www.acmepay.io") == "acmepay.io"


def test_enrich_company_profile():
    p = leads.enrich_company("acmepay.io")
    assert p["ok"] and p["name"] == "Acme Pay Inc."
    assert p["employees"] == {"min": 51, "max": 200}
    assert "IN" in p["country_hints"]
    assert set(p["gtm_motion"]) == {"sales-led", "product-led"}
    assert {"pricing", "careers", "docs", "demo"} <= set(p["pages"])
    assert p["pricing"]["free_plan"] and p["pricing"]["usage_based"] and p["pricing"]["enterprise_tier"]
    assert {"sales@acmepay.io", "hello@acmepay.io"} <= set(p["role_emails"])
    tech = {t["name"] for t in p["tech"]}
    assert {"Stripe", "HubSpot", "Next.js", "Cloudflare", "Greenhouse"} <= tech
    h = p["hiring"]
    assert h["open_roles"] == 6 and h["ats"] == "greenhouse" and h["matched_by"] == "link-on-site"
    assert h["by_department"]["sales"] == 3  # AE + 2 SDRs
    assert any("RevOps" in s for s in h["signals"])


def test_score_and_disqualify():
    p = leads.enrich_company("acmepay.io")
    icp = ICP(keywords=["fraud detection", "fintech", "chargebacks"], tech_any=["Stripe"], countries=["IN"],
              min_employees=50, max_employees=500, require_pages=["pricing", "docs"],
              hiring_departments=["sales"], gtm_motion="sales-led")
    s = leads.score_company(p, icp)
    assert s["tier"] == "A" and s["score"] >= 75, s
    bad = leads.score_company(p, ICP(keywords=["fraud detection"], tech_none=["HubSpot"]))
    assert bad["tier"] == "X" and bad["disqualified"]
    unknown = leads.score_company({**p, "country_hints": []}, ICP(countries=["US"]))
    assert "location" in unknown["missing_data"]


def test_export_accounts(tmp_path):
    p = leads.enrich_company("acmepay.io")
    leads.score_company(p, ICP(keywords=["fraud detection"]))
    out = leads.export_accounts(path=str(tmp_path / "a.csv"))
    rows = list(csv.DictReader(open(out["path"])))
    assert out["rows"] == 1 and rows[0]["domain"] == "acmepay.io" and rows[0]["tier"]


def test_country_from_schema_org_iso_code_and_job_locations():
    from atlas_gtm.leads import _country_votes

    facts = {"address": {"addressLocality": "San Francisco", "addressRegion": "CA", "addressCountry": "US"}}
    assert _country_votes("posthog.com", facts, [], "").most_common(1)[0][0] == "US"
    # a US entity page, but most open roles are in Bengaluru -> India wins
    us_page = {"address": {"addressLocality": "Miami Beach", "addressCountry": "US"}}
    votes = _country_votes("razorpay.com", us_page, [], "", {"Bengaluru": 18, "Kuala Lumpur, Malaysia": 4})
    assert [c for c, _ in votes.most_common()][:3] == ["IN", "MY", "US"]


def test_hiring_signals_cover_more_departments_and_specific_titles_win():
    from atlas_gtm.leads import _department

    assert _department("Product Manager II - AI") == "product"
    assert _department("Associate Manager, HRBP") == "people"
    assert _department("Solutions Engineer") == "customer success"
    assert _department("Lead Database Administrator") == "engineering"
    assert _department("Senior Backend Engineer") == "engineering"


def test_unknown_data_scores_neutral_so_verified_match_wins():
    from atlas_gtm.leads import ICP, score_company

    icp = ICP(keywords=["payments"], countries=["IN"])
    base = {"ok": True, "domain": "x.com", "title": "Payments platform", "description": "", "headings": [],
            "text_sample": ""}
    match = score_company({**base, "domain": "in.com", "country_hints": ["IN"]}, icp)["score"]
    unknown = score_company({**base, "domain": "unk.com", "country_hints": []}, icp)["score"]
    mismatch = score_company({**base, "domain": "us.com", "country_hints": ["US"]}, icp)["score"]
    assert match > unknown > mismatch


def test_keywords_tolerate_plurals():
    from atlas_gtm.leads import _contains

    assert _contains("we process payment links", "payments")
    assert _contains("instant payments for merchants", "payment")
    assert not _contains("repayment schedules", "payment")
    assert _contains("our business", "business")


def test_discovery_reads_lists_and_skips_institutions(isolated, monkeypatch):
    from atlas_gtm import leads

    results = [
        {"title": "Top 10 Fraud Detection Startups in India (2026)", "url": "https://blog.example.com/blog/top-fraud-startups",
         "snippet": "", "source": "searxng"},
        {"title": "Sentinel - Fraud API", "url": "https://sentinel.dev/", "snippet": "Real-time risk scoring", "source": "searxng"},
        {"title": "IndiaAI startup page", "url": "https://indiaai.gov.in/startup/insight-ai", "snippet": "", "source": "searxng"},
        {"title": "someone/toy-dashboard", "url": "https://github.com/someone/toy-dashboard", "snippet": "", "source": "github",
         "extra": {"stars": 3, "homepage": "https://toy-dashboard.example.org"}},
        {"title": "bigco/sdk", "url": "https://github.com/bigco/sdk", "snippet": "", "source": "github",
         "extra": {"stars": 5400, "homepage": "https://bigco.com"}},
    ]
    monkeypatch.setattr(leads, "search", lambda q, s, limit: {"results": results, "errors": {}})
    isolated.overrides["https://blog.example.com/blog/top-fraud-startups"] = (
        '<html><body><main><h1>Top 10</h1><p>Our picks.</p>'
        '<a href="https://acmepay.io">Acme Pay</a> <a href="https://riskly.in/">Riskly</a>'
        '<a href="https://www.linkedin.com/company/x">LinkedIn</a> <a href="https://blog.example.com/about">About us</a>'
        '<a href="https://api.whatsapp.com/send?text=hi"></a> <a href="https://demo-app.vercel.app">Demo</a>'
        '<a href="https://nodejs.org/api/http.html">HTTP handler</a>'
        '<a href="https://news.example.com/2026/a-long-story">According to a detailed report by the news desk</a>'
        '</main></body></html>')
    out = leads.discover_companies("fraud detection startups India", limit=10)
    doms = [c["domain"] for c in out["candidates"]]
    assert doms == ["sentinel.dev", "bigco.com", "acmepay.io", "riskly.in"]
    assert out["candidates"][2]["found_via"] == "list" and "Top 10" in out["candidates"][2]["evidence"]["snippet"]
    assert out["lists_read"][0]["url"].endswith("top-fraud-startups")


def test_discovery_reads_publisher_lists_but_never_lists_publishers(isolated, monkeypatch):
    from atlas_gtm import leads

    results = [
        {"title": "TechCrunch: Riskly raises $12M", "url": "https://techcrunch.com/2026/12/01/riskly-raises/",
         "snippet": "", "source": "searxng"},
        {"title": "15 Payment Gateway Startups In India To Watch", "url": "https://inc42.com/features/payment-startups/",
         "snippet": "", "source": "searxng"},
        {"title": "Sentinel - Fraud API", "url": "https://sentinel.dev/", "snippet": "", "source": "searxng"},
    ]
    monkeypatch.setattr(leads, "search", lambda q, s, limit: {"results": results, "errors": {}})
    isolated.overrides["https://inc42.com/features/payment-startups"] = (
        '<html><body><main><h1>15 startups</h1><p>Our list.</p>'
        '<a href="https://cashfree.com">Cashfree</a> <a href="https://easebuzz.in/">Easebuzz</a>'
        '<a href="https://yourstory.com/companies">YourStory</a> <a href="https://inc42.com/buzz/">More news</a>'
        '</main></body></html>')
    out = leads.discover_companies("payment gateway startups India", limit=10)
    assert [c["domain"] for c in out["candidates"]] == ["sentinel.dev", "cashfree.com", "easebuzz.in"]
    assert [x["url"] for x in out["lists_read"]] == ["https://inc42.com/features/payment-startups/"]

    excluded = leads.discover_companies("payment gateway startups India", limit=10, exclude_domains=["inc42.com"])
    assert excluded["lists_read"] == [] and [c["domain"] for c in excluded["candidates"]] == ["sentinel.dev"]
