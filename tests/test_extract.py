from atlas_gtm.extract import organization_facts, parse_html
from atlas_gtm.techstack import detect

from .conftest import fixture


def test_parse_company_page():
    page = parse_html(fixture("acme_home.html"), "https://acmepay.io/")
    assert page.title.startswith("Acme Pay")
    assert "fraud detection API" in page.description
    assert page.site_name == "Acme Pay"
    assert ("h1", "Stop payment fraud before it happens") in page.headings
    assert "sales@acmepay.io" in page.emails and "hello@acmepay.io" in page.emails
    assert page.phones == ["+91 80 1234 5678"]
    assert page.socials["twitter"].endswith("/acmepay") and "github" in page.socials
    assert page.images_total == 2 and page.images_missing_alt == 1
    assert "38%" in page.text and "Book a demo" not in page.text  # nav stripped from main content
    facts = organization_facts(page)
    assert facts["name"] == "Acme Pay Inc." and facts["foundingDate"] == "2019"


def test_detect_tech_stack():
    names = {t["name"] for t in detect(fixture("acme_home.html"), {"server": "cloudflare"})}
    assert {"Stripe", "HubSpot", "Next.js", "Cloudflare"} <= names
    assert "Salesforce" not in names


def test_no_false_positive_from_text_mentions():
    html = "<html><body><p>We integrate with HubSpot, Salesforce and 6sense.</p></body></html>"
    assert detect(html) == []
