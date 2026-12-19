from atlas_gtm import seo


def test_seo_audit_finds_issues():
    r = seo.seo_audit("https://acmepay.io", keyword="fraud detection API")
    assert r["ok"] and 0 < r["score"] <= 100
    assert r["keyword"]["in_title"] and r["keyword"]["in_description"]
    assert any("thin content" in i["issue"] for i in r["issues"])


def test_watch_page_diff(isolated):
    url = "https://example.org/pricing"
    isolated.overrides[url] = "<html><body><main><p>Pro plan costs $49 per month for small teams.</p></main></body></html>"
    assert seo.watch_page(url)["status"] == "first snapshot saved"
    assert seo.watch_page(url)["changed"] is False
    isolated.overrides[url] = "<html><body><main><p>Pro plan costs $59 per month for small teams.</p></main></body></html>"
    diff = seo.watch_page(url)
    assert diff["changed"] and "$59" in diff["added"][0] and "$49" in diff["removed"][0]


def test_one_keyword_mention_on_a_short_page_is_not_stuffing():
    r = seo.seo_audit("https://acmepay.io", keyword="fraud detection API")
    assert r["keyword"]["occurrences"] == 1 and not any("density" in i["issue"] for i in r["issues"])


def test_watch_page_reports_readable_times(isolated):
    url = "https://example.org/plans"
    isolated.overrides[url] = "<html><body><main><p>Starter plan costs $19 per month for small teams.</p></main></body></html>"
    assert seo.watch_page(url)["changed"] is None
    assert seo.watch_page(url)["previous_at"].endswith("Z")


def test_reading_ease_counts_lines_without_full_stops_as_sentences():
    table = "\n".join(["Ubuntu Pro for desktops", "Security patching for ten years", "Free for personal use on five machines"] * 12)
    prose = " ".join(["Ubuntu Pro for desktops gives security patching for ten years."] * 12)
    assert seo.flesch_reading_ease(table) > 40 and abs(seo.flesch_reading_ease(table) - seo.flesch_reading_ease(prose)) < 40
