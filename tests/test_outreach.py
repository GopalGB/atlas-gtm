from atlas_gtm import leads, outreach
from atlas_gtm.outreach import Offer


def test_render_reports_missing_fields():
    text, missing = outreach.render("Hi {{first_name}}, {{hook}}", {"first_name": "Sam"})
    assert text.startswith("Hi Sam") and missing == ["hook"]


def test_lint_flags_spam_and_caps():
    r = outreach.lint_email("ACT NOW!!!", "Dear friend, this is a 100% FREE GUARANTEE. Click here http://a http://b http://c")
    joined = " ".join(r["issues"])
    assert "spam-trigger" in joined and "links" in joined and r["score"] < 60


def test_sequence_uses_evidence_hooks():
    p = leads.enrich_company("acmepay.io")
    seq = outreach.build_sequence(p, Offer(product="LedgerSync", value_prop="cut reconciliation time in half",
                                           proof_point="Used by 40 fintech finance teams.", sender_name="Alex"),
                                  first_name="Priya", segment="fintech")
    assert seq["ok"] and len(seq["steps"]) == 4
    first = seq["steps"][0]
    assert "Priya" in first["body"] and "Acme Pay" in first["body"]
    assert any(h["type"] == "hiring" for h in seq["all_hooks"])
    assert all(h.get("evidence") for h in seq["all_hooks"])


def test_trigger_sequence_has_no_unfilled_fields_without_pain_or_segment():
    from atlas_gtm.outreach import Offer, build_sequence

    profile = {"name": "Acme Pay", "domain": "acmepay.io",
               "hiring": {"open_roles": 6, "by_department": {"sales": 3, "engineering": 3}}}
    offer = Offer(product="Sentinel", value_prop="cut fraud losses", proof_point="A lender cut chargebacks 38%.",
                  cta="Worth a look?", sender_name="Alex")
    for seq in ("trigger_based", "cold_4_step", "linkedin_connect"):
        out = build_sequence(profile, offer, seq, first_name="Priya")
        for step in out["steps"]:
            assert step["unfilled"] == [], (seq, step)
            assert "{{" not in step["body"] and "  " not in step["body"]
    with_pain = build_sequence(profile, offer.model_copy(update={"pain": "chargeback disputes"}), "trigger_based",
                               first_name="Priya", segment="fintech")
    assert "chargeback disputes tends to follow" in with_pain["steps"][0]["body"]


def test_find_pages_prefers_section_index():
    from atlas_gtm.extract import parse_html
    from atlas_gtm.leads import _find_pages

    html = ('<a href="/blog/our-marketing">How we do marketing</a><a href="/blog">Blog</a>'
            '<a href="/customers/ycombinator">YC story</a><a href="/us/pricing/">Pricing</a>')
    pages = _find_pages(parse_html(html, "https://example.com"))
    assert pages["blog"] == "https://example.com/blog"
    assert pages["pricing"] == "https://example.com/us/pricing/"
    assert pages["customers"] == "https://example.com/customers/ycombinator"


def test_proof_point_keeps_proper_nouns_and_ubiquitous_tech_is_not_a_hook():
    from atlas_gtm.outreach import Offer, build_sequence, personalization_hooks

    profile = {"name": "Acme Pay", "domain": "acmepay.io",
               "tech": [{"name": "Google Analytics", "category": "analytics", "evidence": "gtag"},
                        {"name": "Stripe", "category": "payments", "evidence": "js.stripe.com"}]}
    hooks = personalization_hooks(profile)
    assert [h["hook_short"] for h in hooks if h["type"] == "technographic"] == ["Acme Pay + Stripe"]
    offer = Offer(product="Sentinel", value_prop="cut fraud", proof_point="A Series B lender cut chargebacks 38% on Sentinel.")
    body = build_sequence(profile, offer, "trigger_based", first_name="Priya")["steps"][1]["body"]
    assert "a Series B lender cut chargebacks 38% on Sentinel" in body
