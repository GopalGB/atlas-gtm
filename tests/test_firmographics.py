"""Wikidata lookup against the standard SPARQL JSON result format. Not run against the live endpoint."""

import json

from atlas_gtm import firmographics, leads
from atlas_gtm.leads import ICP

SPARQL = "https://query.wikidata.org/sparql"


def lit(value, **extra):
    return {"type": "literal", "value": value, **extra}


def row(entity="Q100", label="Acme Pay", **fields):
    return {"item": {"type": "uri", "value": f"http://www.wikidata.org/entity/{entity}"}, "itemLabel": lit(label),
            **{k: lit(v) for k, v in fields.items()}}


def serve(isolated, rows):
    isolated.serve(SPARQL, json.dumps({"head": {"vars": []}, "results": {"bindings": rows}}),
                   content_type="application/sparql-results+json")


def test_lookup_takes_the_latest_headcount_and_the_headquarters_country(isolated):
    serve(isolated, [
        row(employees="900", asOf="2021-01-01T00:00:00Z", cc="US", hqcc="IN", inception="2019-03-01T00:00:00Z",
            industryLabel="financial technology"),
        row(employees="1450", asOf="2024-01-01T00:00:00Z", cc="US", hqcc="IN", inception="2019-03-01T00:00:00Z",
            industryLabel="payment system"),
        row(employees="300", cc="US", hqcc="IN"),  # undated figure: older than any dated one
    ])
    facts, err = firmographics.lookup("acmepay.io")
    assert err is None and facts == {
        "source": "wikidata", "entity": "Q100", "url": "https://www.wikidata.org/wiki/Q100", "name": "Acme Pay",
        "employees": 1450, "employees_as_of": "2024", "country": "IN", "founded": "2019",
        "industries": ["financial technology", "payment system"]}


def test_company_entry_is_preferred_over_its_product_and_no_match_is_none(isolated):
    serve(isolated, [row("Q7", "Bitbucket"), row("Q8", "Atlassian", employees="12000", cc="AU")])
    assert firmographics.lookup("bitbucket.org")[0]["entity"] == "Q8"
    serve(isolated, [])
    assert firmographics.lookup("tiny-startup.io") == (None, None)
    assert firmographics.lookup("127.0.0.1") == (None, None) and firmographics.lookup("localhost") == (None, None)
    isolated.serve(SPARQL, "<html>rate limited</html>", content_type="text/html")
    assert firmographics.lookup("acmepay.io") == (None, "wikidata: unreadable response")


def test_query_matches_the_site_however_its_address_was_recorded(isolated, monkeypatch):
    seen = {}
    real = isolated.get

    def spy(url, **kw):
        seen.update(kw.get("params") or {})
        return real(url, **kw)

    monkeypatch.setattr(isolated, "get", spy)
    serve(isolated, [])
    firmographics.lookup("acmepay.io")
    for form in ("<https://acmepay.io>", "<https://acmepay.io/>", "<https://www.acmepay.io/>", "<http://www.acmepay.io>"):
        assert form in seen["query"]
    assert "wdt:P856" in seen["query"] and seen["format"] == "json"


def test_enrichment_fills_missing_size_and_country_from_the_public_record(isolated):
    isolated.serve("https://riskly.com", '<html><head><title>Riskly</title></head><body><main>'
                                         "<p>Riskly helps lenders underwrite faster.</p></main></body></html>")
    serve(isolated, [row("Q55", "Riskly", employees="320", asOf="2025-06-30T00:00:00Z", hqcc="SG", inception="2017-01-01T00:00:00Z")])
    p = leads.enrich_company("riskly.com", include_hiring=False)
    assert p["employees"] == {"min": 320, "max": 320, "source": "wikidata", "as_of": "2025"}
    assert p["country"] == "SG" and p["facts"]["foundingDate"] == "2017" and p["firmographics"]["entity"] == "Q55"
    s = leads.score_company(p, ICP(countries=["SG"], min_employees=100, max_employees=1000))
    assert s["score"] == 100 and not s["missing_data"]
    assert "employees 320 (wikidata, 2025)" in s["reasons"]


def test_the_company_site_wins_over_the_public_record(isolated):
    serve(isolated, [row(employees="9000", asOf="2025-01-01T00:00:00Z", hqcc="US")])
    p = leads.enrich_company("acmepay.io", include_hiring=False)  # the fixture site states 51-200 and Bengaluru, India
    assert p["employees"] == {"min": 51, "max": 200} and p["country"] == "IN" and p["country_hints"] == ["IN", "US"]
    assert p["facts"]["foundingDate"] == "2019"

    off = leads.enrich_company("acmepay.io", include_hiring=False, include_firmographics=False)
    assert "firmographics" not in off and off["country_hints"] == ["IN"]


def test_lookup_failure_is_recorded_and_changes_nothing(isolated):
    isolated.serve(SPARQL, status=429)
    p = leads.enrich_company("acmepay.io", include_hiring=False)
    assert p["firmographics"] == {"error": "wikidata: HTTP 429"} and p["employees"] == {"min": 51, "max": 200}
