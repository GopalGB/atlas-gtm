from atlas_gtm import registry


def test_every_tool_is_documented():
    specs = registry.specs()
    assert len(specs) >= 25
    for s in specs:
        assert len(s.summary) > 30, s.name
        schema = s.input_schema
        assert schema["type"] == "object"
        for name, prop in schema["properties"].items():
            assert prop.get("description") or "$ref" in prop, f"{s.name}.{name} has no description"


def test_exports_have_unique_names():
    for fmt in ("anthropic", "openai", "json"):
        data = registry.export(fmt)
        names = [d.get("name") or d["function"]["name"] for d in data]
        assert len(names) == len(set(names))


def test_call_errors_are_data():
    assert registry.call("does_not_exist")["ok"] is False
    bad = registry.call("lint_email", {"subject": 1})
    assert bad["ok"] is False and bad["error"] == "invalid arguments"
    ok = registry.call("source_credibility", {"urls": ["https://www.sec.gov/x", "https://reddit.com/r/x"]})
    tiers = [s["tier"] for s in ok["result"]["sources"]]
    assert tiers == ["primary-official", "community"]


def test_offline_flags():
    offline = {s.name for s in registry.specs() if not s.network}
    assert {"lint_email", "research_check_citations", "score_accounts"} <= offline
    assert {s.name for s in registry.specs() if s.side_effects} == {"crm_push_hubspot"}


def test_company_news_drops_old_items_and_sorts_newest_first(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from atlas_gtm import tools

    now = datetime.now(timezone.utc)
    iso = lambda days: (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    fake = {"query": "q", "sources_used": [], "errors": {}, "results": [
        {"title": "old HN launch", "published": "2015-03-22T10:00:00Z", "source": "hackernews_recent"},
        {"title": "raised Series C", "published": iso(40), "source": "news"},
        {"title": "undated mention", "published": None, "source": "news"},
        {"title": "new product", "published": (now - timedelta(days=3)).strftime("%a, %d %b %Y %H:%M:%S GMT"),
         "source": "news"},
    ]}
    monkeypatch.setattr(tools, "_search", lambda *a, **k: fake)
    out = tools.company_news("Acme", limit=5)
    assert [r["title"] for r in out["results"]] == ["new product", "raised Series C", "undated mention"]
    assert out["dropped_as_old"] == 1 and out["results"][0]["age_days"] == 3


def test_status_reports_saved_work_without_creating_a_workspace(tmp_path, monkeypatch):
    from atlas_gtm import config

    monkeypatch.setenv("ATLAS_WORKSPACE", str(tmp_path / "fresh"))
    config.get_settings.cache_clear()
    status = registry.call("atlas_status")["result"]
    assert status["saved"] == {"accounts": 0, "ledgers": 0} and not (tmp_path / "fresh").exists()
    registry.call("save_note", {"title": "n", "content": "c"})
    assert (tmp_path / "fresh" / "atlas.db").is_file()


def test_tool_reported_failure_is_lifted_to_the_top_level():
    gone = registry.call("fetch_page", {"url": "https://gone.example.com/x"})
    assert gone == {"ok": False, "error": "HTTP 404", "url": "https://gone.example.com/x"}
    page = registry.call("fetch_page", {"url": "https://acmepay.io"})
    assert page["ok"] is True and "ok" not in page["result"]
