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
