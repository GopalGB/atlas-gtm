"""account_changes: read a company again and report what is different."""

import json
from datetime import datetime, timedelta, timezone

from atlas_gtm import leads, outreach, registry
from atlas_gtm.config import get_settings
from atlas_gtm.outreach import Offer
from atlas_gtm.store import Workspace

from .conftest import fixture

BOARD = "https://boards-api.greenhouse.io/v1/boards/acmepay/jobs"


def age_snapshot(domain: str, days: int) -> None:
    """Pretend the saved enrichment was taken `days` ago."""
    ws = Workspace(get_settings().workspace)
    acc = ws.get_account(domain)
    acc["data"]["enriched_at"] = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ws.upsert_account(domain, acc["name"], acc["data"])


def grow(isolated) -> None:
    """Three weeks later: more sales roles, Segment added, HubSpot gone, a new price, a security page."""
    jobs = json.loads(fixture("greenhouse_acmepay.json"))
    jobs["jobs"] += [{"title": "Account Executive, Mid-Market", "location": {"name": "Mumbai"},
                      "absolute_url": f"https://boards.greenhouse.io/acmepay/jobs/9{i}"} for i in range(4)]
    isolated.serve(BOARD, json.dumps(jobs), content_type="application/json")
    home = (fixture("acme_home.html")
            .replace('<script src="//js.hs-scripts.com/123456.js"></script>', '<script src="https://cdn.segment.com/analytics.js/v1/x/analytics.min.js"></script>')
            .replace('<a href="/demo">Book a demo</a>', '<a href="/demo">Book a demo</a> <a href="/security">Security</a>')
            .replace("<title>Acme Pay | Fraud detection API for fintech</title>", "<title>Acme Pay | Risk platform for fintech</title>"))
    isolated.serve("https://acmepay.io", home, content_type="text/html")
    isolated.serve("https://acmepay.io/pricing", fixture("acme_pricing.html").replace("$0.02 per transaction", "$0.03 per transaction"))


def test_first_call_saves_a_baseline_and_an_unchanged_site_reports_nothing(isolated):
    first = registry.call("account_changes", {"domain": "acmepay.io"})["result"]
    assert first["status"] == "first snapshot saved" and first["changed"] is None
    same = registry.call("account_changes", {"domain": "acmepay.io"})["result"]
    assert same["changed"] is False and same["changes"] == [] and same["since"].endswith("Z")
    assert not (get_settings().workspace / "changes").exists()


def test_changes_are_reported_recorded_and_become_outreach_triggers(isolated):
    leads.enrich_company("acmepay.io")
    age_snapshot("acmepay.io", 21)
    grow(isolated)

    out = registry.call("account_changes", {"domain": "acmepay.io"})["result"]
    said = [c["change"] for c in out["changes"]]
    assert out["changed"] is True
    assert "open roles 6 -> 10" in said and "sales roles 3 -> 7" in said
    assert "started using Segment (analytics)" in said and "stopped using HubSpot (marketing-automation)" in said
    assert "price points changed" in said and "new security page" in said and "home page title changed" in said
    price = next(c for c in out["changes"] if c["change"] == "price points changed")
    assert price["added"] == ["$0.03"] and price["removed"] == ["$0.02"]

    # every fetch in the second look bypassed the day's cache
    history = (get_settings().workspace / "changes" / "acmepay.io.jsonl").read_text().splitlines()
    assert len(history) == 1 and json.loads(history[0])["changes"] == out["changes"]

    hooks = registry.call("outreach_hooks", {"domain": "acmepay.io", "include_news": False})["result"]["hooks"]
    assert hooks[0] == {"hook": "Noticed Acme Pay's open sales roles went from 3 to 7 in the last 3 weeks.",
                        "hook_short": "Acme Pay's sales hiring", "type": "change",
                        "evidence": hooks[0]["evidence"]}
    assert hooks[0]["evidence"].startswith("Atlas snapshots 20") and hooks[1]["hook"].startswith("Saw Acme Pay added Segment")

    seq = outreach.build_sequence(Workspace(get_settings().workspace).get_account("acmepay.io")["data"],
                                  Offer(product="Sentinel", value_prop="cut fraud losses", sender_name="Alex", pain="chargebacks"),
                                  "trigger_based", first_name="Priya")
    assert "went from 3 to 7 in the last 3 weeks. That usually puts chargebacks on the agenda." in seq["steps"][0]["body"]
    assert not seq["warnings"]

    # nothing new on the next look: the last known change is kept, and no second history line is written
    quiet = registry.call("account_changes", {"domain": "acmepay.io"})["result"]
    assert quiet["changed"] is False
    assert Workspace(get_settings().workspace).get_account("acmepay.io")["data"]["last_changes"]["changes"] == out["changes"]
    assert len((get_settings().workspace / "changes" / "acmepay.io.jsonl").read_text().splitlines()) == 1


def test_several_pricing_changes_make_one_hook():
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    profile = {"name": "BigCo", "domain": "bigco.com", "last_changes": {"since": now, "at": now, "changes": [
        {"kind": "pricing", "change": "added a free trial", "flag": "free_trial"},
        {"kind": "pricing", "change": "price points changed", "added": ["$129/mo"], "removed": ["$99/mo"]}]}}
    hooks = outreach.personalization_hooks(profile)
    assert [h["hook"] for h in hooks] == [
        "Noticed BigCo changed its pricing in the last day (added a free trial; price points changed)."]


def test_old_changes_stop_being_triggers(isolated):
    stale = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
    profile = {"name": "Acme Pay", "domain": "acmepay.io", "last_changes": {"since": "2026-01-01T00:00:00Z", "at": stale, "changes": [
        {"kind": "hiring", "change": "sales roles 3 -> 7", "department": "sales", "from": 3, "to": 7}]}}
    assert outreach.personalization_hooks(profile) == []
    profile["last_changes"]["at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert [h["type"] for h in outreach.personalization_hooks(profile)] == ["change"]


def test_a_site_that_cannot_be_read_is_a_failure_and_keeps_the_saved_profile(isolated):
    leads.enrich_company("acmepay.io")
    isolated.serve("https://acmepay.io", status=503)
    isolated.serve("https://www.acmepay.io", status=503)
    out = registry.call("account_changes", {"domain": "acmepay.io"})
    assert out["ok"] is False and "HTTP 503" in out["error"]
    assert Workspace(get_settings().workspace).get_account("acmepay.io")["data"]["name"] == "Acme Pay Inc."


def test_diff_ignores_unknowns_instead_of_reporting_them_as_changes():
    old = {"hiring": {"ats": None, "open_roles": 0}, "pricing": None, "tech": [], "pages": {}, "title": "A", "employees": None}
    new = {"hiring": {"ats": None, "open_roles": 0}, "pricing": {"free_plan": True, "price_points": ["$9"]}, "tech": [],
           "pages": {}, "title": "A", "employees": None}
    assert leads.diff_profiles(old, new) == []  # a pricing page read for the first time is not a price change
    found = leads.diff_profiles(old, {**new, "hiring": {"ats": "lever", "open_roles": 4}})
    assert [c["change"] for c in found] == ["job board found (lever): 4 open roles"]


def test_department_counts_from_a_partly_read_board_are_not_compared():
    def hiring(total, sales):  # only 100 of the board's roles were read
        return {"ats": "smartrecruiters", "open_roles": total, "by_department": {"sales": sales, "engineering": 100 - sales}}

    found = leads.diff_profiles({"hiring": hiring(400, 30)}, {"hiring": hiring(430, 55)})
    assert [c["change"] for c in found] == ["open roles 400 -> 430"]
