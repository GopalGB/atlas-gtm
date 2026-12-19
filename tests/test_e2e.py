"""Whole workflows through `registry.call`, the one entry point behind MCP, the CLI and autopilot.

Each test walks a pipeline the way an agent would and checks the contract agents rely on:
one top-level `ok`, failures that say why, and unknown data that is never scored as a negative.
"""

import csv
import json

import pytest
from typer.testing import CliRunner

from atlas_gtm import config, registry
from atlas_gtm.cli import app

from .conftest import make_pdf

ICP = {"keywords": ["fraud", "fintech", "lending"], "countries": ["IN"], "tech_any": ["Stripe"],
       "require_pages": ["pricing", "docs"], "hiring_departments": ["sales"], "gtm_motion": "sales-led",
       "min_employees": 20, "max_employees": 1000}
OFFER = {"product": "Sentinel Risk API", "value_prop": "cut fraud losses without adding checkout friction",
         "proof_point": "A Series B lender cut chargebacks 38% in its first quarter on Sentinel.",
         "sender_name": "Alex", "sender_company": "Sentinel", "pain": "chargeback disputes"}
LIST_PAGE = ('<html><head><title>Top 10 Fraud Detection Startups in India</title></head><body><main><h1>Top 10</h1>'
             '<p>Our picks for this year.</p><a href="https://acmepay.io">Acme Pay</a> '
             '<a href="https://riskly.in/">Riskly</a> <a href="https://deadco.io/">DeadCo</a></main></body></html>')
RISKLY = ('<html><head><title>Riskly</title></head><body><main><p>Riskly helps lenders underwrite faster. '
          '<a href="/pricing">Pricing</a></p></main></body></html>')


def ok(name: str, args: dict | None = None) -> dict:
    out = registry.call(name, args)
    assert out["ok"], out
    assert "ok" not in out["result"], f"{name} left a nested ok in its result"
    return out["result"]


@pytest.fixture
def web(isolated, monkeypatch):
    """A small internet: a SearXNG instance, a list article, two live company sites and a dead one."""
    monkeypatch.setenv("SEARXNG_URL", "https://searx.test")
    config.get_settings.cache_clear()
    isolated.serve("https://searx.test/search", content_type="application/json", text=json.dumps({"results": [
        {"title": "Top 10 Fraud Detection Startups in India (2026)", "url": "https://blog.example.com/blog/top-fraud-startups"},
        {"title": "Acme Pay | Fraud detection API", "url": "https://acmepay.io/", "content": "Real-time risk scoring"},
    ]}))
    isolated.serve("https://blog.example.com/blog/top-fraud-startups", LIST_PAGE)
    isolated.serve("https://riskly.in", RISKLY)
    isolated.serve("https://deadco.io", status=0, error="ConnectError: name resolution failed")
    isolated.serve("https://www.deadco.io", status=0, error="ConnectError: name resolution failed")
    return isolated


def test_lead_pipeline_from_discovery_to_outreach(web, tmp_path):
    assert ok("atlas_status")["web_search_provider"] == "searxng"

    found = ok("discover_companies", {"query": "fraud detection startups India", "sources": ["web"]})
    domains = [c["domain"] for c in found["candidates"]]
    assert domains == ["acmepay.io", "riskly.in", "deadco.io"]

    assert ok("enrich_company", {"domain": "acmepay.io"})["name"] == "Acme Pay Inc."
    assert ok("enrich_company", {"domain": "riskly.in"})["hiring"]["ats"] is None

    # A site we could not read is a failed call that says why, never a company with a score of zero.
    dead = registry.call("enrich_company", {"domain": "deadco.io"})
    assert dead["ok"] is False and "name resolution failed" in dead["error"] and dead["domain"] == "deadco.io"
    unscored = registry.call("score_company", {"domain": "deadco.io", "icp": ICP})
    assert unscored["ok"] is False and "score" not in unscored
    undrafted = registry.call("outreach_sequence", {"domain": "deadco.io", "offer": OFFER})
    assert undrafted["ok"] is False and "steps" not in undrafted

    acme = ok("score_company", {"domain": "acmepay.io", "icp": ICP})
    assert acme["tier"] == "A" and not acme["missing_data"]
    riskly = ok("score_company", {"domain": "riskly.in", "icp": ICP})
    # No job board and no headcount were found: both unknown, both neutral, both listed.
    assert riskly["components"]["hiring"] == 0.5 and riskly["components"]["size"] == 0.5
    assert set(riskly["missing_data"]) == {"hiring data", "employee count"}

    ranked = ok("score_accounts", {"icp": ICP, "domains": ["riskly.in", "acmepay.io", "never-enriched.com"]})
    assert [a["domain"] for a in ranked["accounts"]] == ["acmepay.io", "riskly.in"]
    assert ranked["not_enriched"] == ["never-enriched.com"]

    listed = ok("list_accounts", {"min_score": 50})
    assert [a["domain"] for a in listed["accounts"]] == ["acmepay.io"] and listed["accounts"][0]["updated_at"].endswith("Z")

    exported = ok("export_accounts", {"path": str(tmp_path / "accounts.csv")})
    rows = list(csv.DictReader(open(exported["path"], encoding="utf-8")))
    assert [r["domain"] for r in rows] == ["acmepay.io", "riskly.in"] and rows[0]["open_roles"] == "6"

    hooks = ok("outreach_hooks", {"domain": "acmepay.io", "include_news": False})["hooks"]
    assert hooks and all(h["evidence"] for h in hooks)

    seq = ok("outreach_sequence", {"domain": "acmepay.io", "offer": OFFER, "first_name": "Priya", "segment": "fintech"})
    assert len(seq["steps"]) == 4 and not seq["warnings"]
    for step in seq["steps"]:
        assert step["unfilled"] == [] and "{{" not in step["body"]
        if step["lint"]:
            relint = ok("lint_email", {"subject": step["subject"], "body": step["body"],
                                       "kind": "cold" if step["day"] == 0 else "followup"})
            assert relint["score"] == step["lint"]["score"] >= 88, (step["day"], relint["issues"])

    push = registry.call("crm_push_hubspot", {"domains": ["acmepay.io"]})
    assert push["ok"] is False and "HUBSPOT_ACCESS_TOKEN" in push["error"]


def test_research_pipeline_from_sources_to_audited_report(isolated):
    urls = ["https://research.example.com/fraud-market", "https://news.example.com/fintech-fraud",
            "https://filings.example.com/annual.pdf", "https://acmepay.io/careers", "https://gone.example.com/x"]
    pdf = make_pdf(["Fraud losses in the fraud detection market grew 31% in 2025, the regulator's annual",
                    "report found, as real-time payment volumes doubled across the region."])
    from atlas_gtm.pdf import extract_pdf

    doc = extract_pdf(pdf)
    isolated.serve(urls[2], doc["text"], content_type="application/pdf", meta={"title": "Annual report 2025", "pages": 1})

    question = "How large is the fraud detection market and how fast is it growing?"
    got = ok("research_gather", {"question": question, "urls": urls})
    by_url = {s["url"]: s["id"] for s in got["sources"]}
    assert list(by_url) == urls[:3] and list(by_url.values()) == [1, 2, 3]
    assert any("grew 31% in 2025" in e["quote"] for e in got["evidence"] if e["source_id"] == 3)
    # A page with nothing on the question is reported, and is not a source anyone can cite.
    assert [n["url"] for n in got["no_quotes"]] == [urls[3]]
    assert got["failed"] == [{"url": urls[4], "error": "HTTP 404"}]
    assert got["possible_conflicts"]

    draft = ("The fraud detection and prevention market was valued at $52.8 billion in 2025 [1].\n"
             "Fraud losses grew 31% in 2025 as real-time payment volumes doubled [3].\n"
             "Chargebacks tripled to 9% of volume [2, 8].\n")
    audit = ok("research_check_citations", {"markdown": draft, "ledger_id": got["ledger_id"]})
    assert audit["supported"] == 2
    assert [i["problem"] for i in audit["issues"]] == ["cites unknown source ids [8]", "unsupported by cited sources"]

    report = ok("research_build_report", {"title": "Fraud market: size & growth", "markdown": draft,
                                          "ledger_id": got["ledger_id"]})
    text = open(report["path"], encoding="utf-8").read()
    assert report["removed_invalid_citations"] == [8]
    assert "- [3] [Annual report 2025](https://filings.example.com/annual.pdf)" in text and "[8]" not in text

    # Asking again with the same pages adds nothing twice; a second gather gets its own ledger.
    again = ok("research_gather", {"question": question, "urls": urls[:2], "ledger_id": got["ledger_id"]})
    assert again["evidence"] == [] and again["totals"] == got["totals"]
    assert ok("research_gather", {"question": question, "urls": urls[:2]})["ledger_id"] != got["ledger_id"]


def test_gather_with_nothing_to_cite_fails_with_reasons(isolated):
    out = registry.call("research_gather", {"question": "fraud detection market size",
                                            "urls": ["https://gone.example.com/x", "https://acmepay.io/careers"]})
    assert out["ok"] is False and out["failed"][0]["error"] == "HTTP 404" and len(out["no_quotes"]) == 1
    assert ok("atlas_status")["saved"]["ledgers"] == 0  # no empty ledger left behind

    missing = registry.call("research_gather", {"question": "q", "urls": ["https://acmepay.io"], "ledger_id": "nope"})
    assert missing["ok"] is False and "no ledger" in missing["error"]
    assert "https://acmepay.io" not in isolated.calls  # checked before fetching anything


def test_fetch_page_reads_text_and_refuses_binary(isolated):
    isolated.serve("https://files.example.com/report.pdf", "Page one text.\nPage two text.", content_type="application/pdf",
                   meta={"title": "Q3 report", "pages": 9, "pages_read": 2})
    isolated.serve("https://files.example.com/logo.png", "\ufffdPNG\ufffd\ufffd\ufffd", content_type="image/png")
    isolated.serve("https://api.example.com/data", '{"plan": "pro"}', content_type="application/json")
    pdf = ok("fetch_page", {"url": "https://files.example.com/report.pdf"})
    assert pdf["title"] == "Q3 report" and pdf["pdf_pages"] == 9 and "Page two text." in pdf["content"]
    assert ok("fetch_page", {"url": "https://api.example.com/data"})["content"] == '{"plan": "pro"}'
    png = registry.call("fetch_page", {"url": "https://files.example.com/logo.png"})
    assert png["ok"] is False and "image/png" in png["error"]
    gone = registry.call("fetch_page", {"url": "https://gone.example.com/x"})
    assert gone == {"ok": False, "error": "HTTP 404", "url": "https://gone.example.com/x"}


def test_searches_that_cannot_run_are_failures_not_empty_results(isolated):
    serp = registry.call("serp_snapshot", {"query": "fraud api"})
    assert serp["ok"] is False and "SEARXNG_URL" in serp["error"]
    news = registry.call("company_news", {"company": "Acme Pay"})
    assert news["ok"] is False and set(news["errors"]) == {"news", "hackernews_recent"}
    found = registry.call("discover_companies", {"query": "fraud detection"})
    assert found["ok"] is False and "web" in found["search_errors"]


def test_cli_exit_code_follows_the_tool(isolated, tmp_path):
    runner = CliRunner()
    good = runner.invoke(app, ["fetch", "https://acmepay.io"])
    assert good.exit_code == 0 and json.loads(good.stdout)["result"]["title"].startswith("Acme Pay")
    bad = runner.invoke(app, ["fetch", "https://gone.example.com/x"])
    assert bad.exit_code == 1 and json.loads(bad.stdout)["error"] == "HTTP 404"

    icp = tmp_path / "icp.yaml"
    icp.write_text("keywords: [fraud]\n")
    scored = runner.invoke(app, ["score", "acmepay.io", "gone.example.com", "--icp", str(icp)])
    out = json.loads(scored.stdout)
    assert scored.exit_code == 0 and [r["domain"] for r in out["result"]] == ["acmepay.io"]
    assert out["errors"][0]["domain"] == "gone.example.com" and "HTTP 404" in out["errors"][0]["error"]
    none = runner.invoke(app, ["score", "gone.example.com", "--icp", str(icp)])
    assert none.exit_code == 1 and json.loads(none.stdout)["ok"] is False

    no_file = runner.invoke(app, ["score", "acmepay.io", "--icp", str(tmp_path / "missing.yaml")])
    assert no_file.exit_code == 1 and "cannot read" in json.loads(no_file.stdout)["error"]
    bad_json = runner.invoke(app, ["call", "lint_email", "--args", "{not json"])
    assert bad_json.exit_code == 1 and "not valid JSON" in json.loads(bad_json.stdout)["error"]


def test_qualify_accounts_runs_the_pipeline_in_one_call(web):
    out = ok("qualify_accounts", {"icp": ICP, "query": "fraud detection startups India",
                                  "domains": ["https://www.riskly.in/pricing"], "limit": 5})
    assert [(a["domain"], a["tier"], a["found_via"]) for a in out["accounts"]] == [
        ("acmepay.io", "A", "searxng"), ("riskly.in", "D", "given")]
    assert out["accounts"][0]["signals"] and set(out["accounts"][1]["missing_data"]) == {"employee count", "hiring data"}
    assert out["unreachable"] == [{"domain": "deadco.io", "error": "could not read https://deadco.io: ConnectError: name resolution failed"}]
    assert out["count"] == 2

    # a second call reuses the saved accounts: no site is fetched again
    before = len(web.calls)
    again = ok("qualify_accounts", {"icp": ICP, "domains": ["acmepay.io", "riskly.in"]})
    assert [a["domain"] for a in again["accounts"]] == ["acmepay.io", "riskly.in"] and len(web.calls) == before

    disq = ok("qualify_accounts", {"icp": {"keywords": ["fraud"], "tech_none": ["HubSpot"]}, "domains": ["riskly.in", "acmepay.io"]})
    assert [(a["domain"], a["tier"]) for a in disq["accounts"]] == [("riskly.in", "D"), ("acmepay.io", "X")]

    nothing = registry.call("qualify_accounts", {"icp": ICP})
    assert nothing["ok"] is False and "query" in nothing["error"]
    dead = registry.call("qualify_accounts", {"icp": ICP, "domains": ["deadco.io"]})
    assert dead["ok"] is False and dead["unreachable"][0]["domain"] == "deadco.io"


def test_qualify_from_the_command_line(web, tmp_path):
    icp = tmp_path / "icp.yaml"
    icp.write_text("keywords: [fraud, fintech]\ncountries: [IN]\n")
    res = CliRunner().invoke(app, ["qualify", "--icp", str(icp), "-d", "acmepay.io", "-d", "deadco.io"])
    out = json.loads(res.stdout)
    assert res.exit_code == 0 and out["result"]["accounts"][0]["domain"] == "acmepay.io"
    assert out["result"]["unreachable"][0]["domain"] == "deadco.io"
