from atlas_gtm import research

URLS = ["https://research.example.com/fraud-market", "https://news.example.com/fintech-fraud"]


def test_gather_builds_verbatim_ledger():
    out = research.gather("How large is the fraud detection market and how fast is it growing?", urls=URLS)
    assert out["totals"]["sources"] == 2
    texts = {s["id"]: s for s in out["sources"]}
    assert len(texts) == 2
    quotes = [e["quote"] for e in out["evidence"]]
    assert any("$52.8 billion" in q for q in quotes)
    assert not any("newsletter" in q for q in quotes)
    # every quote must be verbatim text from a fixture page
    from .conftest import fixture
    corpus = fixture("article_market.html") + fixture("article_news.html")
    assert all(q in corpus for q in quotes)
    # the $52.8B figure appears in both sources -> corroborated
    big = [e for e in out["evidence"] if "52.8" in e["quote"]]
    assert any(e["corroborated_by"] for e in big)
    # 18.7% vs 16% growth -> flagged as a possible conflict
    assert out["possible_conflicts"]


def test_verify_check_and_report():
    out = research.gather("fraud detection market size and growth", urls=URLS)
    lid = out["ledger_id"]
    v = research.verify_claims([
        "The fraud detection and prevention market was valued at $52.8 billion in 2025.",
        "The market was valued at $90 billion in 2025.",
        "Penguins are excellent at skiing in the Alps.",
    ], lid)
    verdicts = [r["verdict"] for r in v["results"]]
    assert verdicts[0] == "supported"
    assert verdicts[1] in ("partial", "unsupported")
    assert verdicts[2] == "unsupported"

    src = {s["url"]: s["id"] for s in out["sources"]}
    market = src["https://research.example.com/fraud-market"]
    draft = (
        f"The fraud detection and prevention market was valued at $52.8 billion in 2025 [{market}].\n"
        f"The market is projected to grow at 18.7% through 2030 [{market}, 99].\n"
        "Revenue doubled to $10 billion last year.\n"
    )
    audit = research.check_citations(draft, lid)
    problems = " ".join(i["problem"] for i in audit["issues"])
    assert "unknown source ids [99]" in problems
    assert "uncited factual claim" in problems
    assert audit["supported"] >= 1

    rep = research.build_report("Fraud market", draft, lid)
    assert rep["removed_invalid_citations"] == [99]
    text = open(rep["path"]).read()
    assert "## Sources" in text and "[99]" not in text and "Citation audit" in text


def test_conflicts_are_reported_once_with_years(isolated):
    from atlas_gtm.research import gather

    page = ("<html><head><title>{t}</title></head><body><main><p>{p}</p>"
            "<p>Analysts track adoption across banks, fintechs and marketplaces in every region worldwide.</p></main></body></html>")
    isolated.overrides["https://a.example.com/fdp"] = page.format(
        t="FDP market A", p="The fraud detection and prevention market size grew from USD 55.98 billion in 2025 to USD 70.19 billion in 2026.")
    isolated.overrides["https://b.example.com/fdp"] = page.format(
        t="FDP market B", p="The fraud detection and prevention market size increased from USD 51.6 billion in 2025 to USD 64.5 billion in 2026.")
    out = gather("What is the fraud detection and prevention market size?",
                 urls=["https://a.example.com/fdp", "https://b.example.com/fdp"])
    conflicts = out["possible_conflicts"]
    assert len(conflicts) == 1
    c = conflicts[0]
    assert c["kind"] == "money" and c["years_a"] == c["years_b"] == ["2025", "2026"]
    assert {frozenset(c["numbers_a"]), frozenset(c["numbers_b"])} == {
        frozenset({"55.98billion", "70.19billion"}), frozenset({"51.6billion", "64.5billion"})}


def test_headings_and_headline_lines_are_not_evidence(isolated):
    from atlas_gtm.research import gather

    isolated.overrides["https://c.example.com/fdp"] = (
        "<html><head><title>FDP Market Size Report</title></head><body><main>"
        "<h1>Fraud Detection Market Size and Share Analysis</h1>"
        "<p>Fraud Detection Market Size And Growth Forecast To 2031</p>"
        "<p>The fraud detection market size reached USD 55.98 billion in 2025, driven by real-time payments.</p>"
        "</main></body></html>")
    out = gather("What is the fraud detection market size?", urls=["https://c.example.com/fdp"])
    quotes = [e["quote"] for e in out["evidence"]]
    assert quotes and all("55.98" in q for q in quotes)
