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
