"""HubSpot push through the real httpx client against a mock of the CRM v3 endpoints.
Request and response shapes follow HubSpot's API reference; this has not been run against a portal."""

import json

import httpx
import pytest

from atlas_gtm import hubspot
from atlas_gtm.config import get_settings
from atlas_gtm.store import Workspace

ACME = {"description": "Fraud API", "url": "https://acme.com", "country": "IN", "employees": {"min": 320, "max": 320},
        "facts": {"foundingDate": "2019-04-01"}, "socials": {"linkedin": "https://www.linkedin.com/company/acme"},
        "tech": [{"name": "Stripe", "category": "payments"}, {"name": "Segment", "category": "analytics"}],
        "hiring": {"ats": "greenhouse", "open_roles": 12, "signals": ["scaling its sales team (5 open roles)"]}}


@pytest.fixture
def portal(monkeypatch):
    """A fake HubSpot portal: one existing company (acme.com, partly filled in by a rep), no atlas_* fields."""
    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "pat-test")
    get_settings.cache_clear()
    ws = Workspace(get_settings().workspace)
    ws.upsert_account("acme.com", "Acme", ACME, score=82, tier="A")
    ws.upsert_account("globex.com", "Globex", {"description": "Everything", "employees": {"min": 51, "max": 200}})
    state = {"seen": [], "properties": {"name", "domain", "description"}, "schema_status": 200, "create_status": 201,
             "existing": {"acme.com": {"id": "101", "properties": {"name": "Acme Payments (key account)", "domain": "acme.com",
                                                                  "description": "Met at Money20/20", "country": None}}}}

    def handler(request):
        body = json.loads(request.content) if request.content else None
        state["seen"].append((request.method, request.url.path, body))
        assert request.headers["authorization"] == "Bearer pat-test"
        path = request.url.path
        if path == "/crm/v3/properties/companies":
            if request.method == "GET":
                return httpx.Response(state["schema_status"], json={"results": [{"name": n} for n in state["properties"]]})
            if state["create_status"] == 201:
                state["properties"].add(body["name"])
            return httpx.Response(state["create_status"], json=body)
        if path.endswith("/search"):
            domain = body["filterGroups"][0]["filters"][0]["value"]
            hit = state["existing"].get(domain)
            return httpx.Response(200, json={"total": int(bool(hit)), "results": [hit] if hit else []})
        if request.method == "PATCH":
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[-1]})
        return httpx.Response(201, json={"id": "202"})

    state["client"] = httpx.Client(transport=httpx.MockTransport(handler))
    return state


def test_push_creates_atlas_fields_fills_gaps_and_never_overwrites_a_rep(portal):
    out = hubspot.push(["acme.com", "https://www.acme.com/about", "globex.com", "unknown.io"], client=portal["client"])
    assert out["ok"] is False and out["error"] == "1 of 3 pushes failed: unknown.io" and out["score_fields"] == "written"
    assert [(r["domain"], r.get("action"), r.get("id")) for r in out["results"]] == [
        ("acme.com", "updated", "101"), ("globex.com", "created", "202"), ("unknown.io", None, None)]

    calls = [(m, p) for m, p, _ in portal["seen"]]
    assert calls[0] == ("GET", "/crm/v3/properties/companies")
    created = [b for m, p, b in portal["seen"] if m == "POST" and p == "/crm/v3/properties/companies"]
    assert [b["name"] for b in created] == ["atlas_score", "atlas_tier", "atlas_signals", "atlas_open_roles", "atlas_tech_stack"]
    assert created[0] == {"name": "atlas_score", "label": "Atlas ICP score", "type": "number", "fieldType": "number",
                          "groupName": "companyinformation"}

    search = next(b for m, p, b in portal["seen"] if p.endswith("/search"))
    assert search["filterGroups"][0]["filters"][0] == {"propertyName": "domain", "operator": "EQ", "value": "acme.com"}

    patch = next(b for m, p, b in portal["seen"] if m == "PATCH")["properties"]
    # the rep's name and description stay; empty fields are filled; atlas_* is always refreshed
    assert "name" not in patch and "description" not in patch and "domain" not in patch
    assert patch == {"website": "https://acme.com", "country": "India", "numberofemployees": 320, "founded_year": "2019",
                     "linkedin_company_page": "https://www.linkedin.com/company/acme", "atlas_score": 82.0, "atlas_tier": "A",
                     "atlas_signals": "scaling its sales team (5 open roles)", "atlas_open_roles": 12,
                     "atlas_tech_stack": "Stripe, Segment"}

    new = [b for m, p, b in portal["seen"] if m == "POST" and p == "/crm/v3/objects/companies"][0]["properties"]
    # no score yet, an employee range rather than a count, no job board: none of those are sent
    assert new == {"name": "Globex", "domain": "globex.com", "description": "Everything"}


def test_second_push_does_not_recreate_fields_and_reports_unchanged(portal):
    hubspot.push(["globex.com"], client=portal["client"])
    portal["existing"]["globex.com"] = {"id": "202", "properties": {"name": "Globex", "domain": "globex.com",
                                                                   "description": "Everything"}}
    portal["seen"].clear()
    out = hubspot.push(["globex.com"], client=portal["client"])
    assert out == {"ok": True, "score_fields": "written",
                   "results": [{"domain": "globex.com", "ok": True, "action": "unchanged", "id": "202", "fields": []}]}
    assert [(m, p) for m, p, _ in portal["seen"]] == [("GET", "/crm/v3/properties/companies"),
                                                     ("POST", "/crm/v3/objects/companies/search")]


@pytest.mark.parametrize("schema_status,create_status,scope", [(403, 201, "read"), (200, 403, "write")])
def test_without_schema_scopes_the_push_still_works_and_says_what_was_skipped(portal, schema_status, create_status, scope):
    portal["schema_status"], portal["create_status"] = schema_status, create_status
    out = hubspot.push(["acme.com"], client=portal["client"])
    assert out["ok"] is True and out["score_fields"] == f"atlas_* fields skipped: the token lacks crm.schemas.companies.{scope}"
    patch = next(b for m, p, b in portal["seen"] if m == "PATCH")["properties"]
    assert not any(k.startswith("atlas_") for k in patch) and patch["country"] == "India"


def test_push_needs_a_token(isolated):
    assert hubspot.push(["acme.com"]) == {"ok": False, "error": "HUBSPOT_ACCESS_TOKEN not set"}
