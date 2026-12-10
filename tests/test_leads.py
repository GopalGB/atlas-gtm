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
