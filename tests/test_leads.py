import csv
import json

from atlas_gtm import leads
from atlas_gtm.leads import ICP, root_domain
from atlas_gtm.outreach import personalization_hooks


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


def test_root_domain_keeps_hosts_that_have_no_parent_company():
    assert root_domain("127.0.0.1:8000") == "127.0.0.1"
    assert root_domain("http://localhost:3000/pricing") == "localhost"
    assert root_domain("https://acme.vercel.app/docs") == "acme.vercel.app"
    assert root_domain("HTTPS://WWW.Acme.COM/") == "acme.com"
    assert root_domain("shop.acme.com.au") == "acme.com.au"


def test_no_job_board_is_unknown_but_an_empty_linked_board_is_zero(isolated):
    icp = ICP(keywords=["lenders"], hiring_departments=["sales"])
    site = '<html><head><title>Riskly</title></head><body><main><p>Riskly helps lenders.</p>{link}</main></body></html>'

    isolated.serve("https://riskly.in", site.format(link=""))
    unknown = leads.enrich_company("riskly.in")
    assert unknown["hiring"]["ats"] is None and "unknown" in unknown["hiring"]["note"]
    s = leads.score_company(unknown, icp)
    assert s["components"]["hiring"] == leads.NEUTRAL and "hiring data" in s["missing_data"]

    isolated.serve("https://quietco.io", site.format(link='<a href="https://jobs.lever.co/quietco">Careers</a>'))
    isolated.serve("https://api.lever.co/v0/postings/quietco?mode=json", "[]", content_type="application/json")
    quiet = leads.enrich_company("quietco.io")
    assert quiet["hiring"]["ats"] == "lever" and quiet["hiring"]["open_roles"] == 0 and quiet["hiring"]["board_verified"]
    s = leads.score_company(quiet, icp)
    assert s["components"]["hiring"] == 0.0 and "hiring data" not in s["missing_data"]


def test_guessed_job_board_is_marked_until_its_postings_point_home(isolated):
    jobs = {"jobs": [{"title": f"Account Executive {i}", "absolute_url": "https://boards.greenhouse.io/apollo/jobs/1",
                      "location": {"name": "Austin"}} for i in range(3)]}
    isolated.serve("https://boards-api.greenhouse.io/v1/boards/apollo/jobs", json.dumps(jobs), content_type="application/json")
    guessed = leads.hiring_signals("apollo.io")
    assert guessed["matched_by"] == "guessed-token" and guessed["board_verified"] is False and "guessing" in guessed["note"]
    hooks = personalization_hooks({"name": "Apollo", "domain": "apollo.io", "hiring": guessed})
    assert all("guessed token" in h["evidence"] for h in hooks)
    scored = leads.score_company({"ok": True, "domain": "apollo.io", "name": "Apollo", "hiring": guessed},
                                 ICP(hiring_departments=["sales"]))
    assert "guessed token" in scored["reasons"][0]

    for j in jobs["jobs"]:
        j["absolute_url"] = "https://www.apollo.io/careers?gh_jid=1"
    isolated.serve("https://boards-api.greenhouse.io/v1/boards/apollo/jobs", json.dumps(jobs), content_type="application/json")
    confirmed = leads.hiring_signals("apollo.io")
    assert confirmed["board_verified"] is True and "note" not in confirmed


def test_enrichment_failure_reports_the_bare_domain_error(isolated):
    isolated.serve("https://blocked.io", status=403)
    out = leads.enrich_company("blocked.io")
    assert out["ok"] is False and out["error"] == "could not read https://blocked.io: HTTP 403 (the site refuses automated clients)"
    assert leads.score_company(out, ICP(keywords=["x"]))["ok"] is False
    assert leads.enrich_company("")["ok"] is False


def test_hosted_sites_are_not_discovery_candidates(isolated, monkeypatch):
    results = [{"title": "Demo", "url": "https://fraud-demo.vercel.app/", "snippet": "", "source": "searxng"},
               {"title": "Sentinel", "url": "https://sentinel.dev/", "snippet": "", "source": "searxng"}]
    monkeypatch.setattr(leads, "search", lambda q, s, limit: {"results": results, "errors": {}})
    assert [c["domain"] for c in leads.discover_companies("fraud api")["candidates"]] == ["sentinel.dev"]


def test_failed_job_board_lookup_is_reported_as_a_failed_lookup(isolated):
    isolated.serve("https://riskly.in", '<html><head><title>Riskly</title></head><body><main><p>Riskly helps lenders.</p></main></body></html>')
    for url in ("https://boards-api.greenhouse.io/v1/boards/riskly/jobs", "https://api.lever.co/v0/postings/riskly?mode=json",
                "https://api.ashbyhq.com/posting-api/job-board/riskly"):
        isolated.serve(url, status=0, error="ProxyError: 403 Forbidden")
    h = leads.hiring_signals("riskly.in")
    assert h["ats"] is None and h["note"].startswith("job board lookups failed (greenhouse: ProxyError")
    assert leads.score_company({"ok": True, "domain": "riskly.in", "hiring": h}, ICP(hiring_departments=["sales"]))["missing_data"] == ["hiring data"]
