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
