import re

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
    assert "That usually puts chargeback disputes on the agenda." in with_pain["steps"][0]["body"]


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


FULL_OFFER = Offer(product="Sentinel Risk API", value_prop="cut fraud losses without adding checkout friction.",
                   proof_point="A Series B lender cut chargebacks 38% in its first quarter on Sentinel.",
                   sender_name="Alex", pain="chargeback disputes")


def test_built_in_sequences_pass_their_own_linter_and_read_as_sentences():
    p = leads.enrich_company("acmepay.io")
    for name in outreach.SEQUENCES:
        seq = outreach.build_sequence(p, FULL_OFFER, name, first_name="Priya", segment="fintech")
        for step in seq["steps"]:
            body = step["body"]
            assert step["unfilled"] == [] and "  " not in body and ".." not in body, (name, body)
            # the legal name stays out of the copy, and a name is never lowercased mid-sentence
            assert "Inc." not in body and "acme Pay" not in body, (name, body)
            # value_prop is a verb phrase: it must follow "to" or "helps ...", never stand as a noun
            assert len(re.findall(r"(?:\bto|teams) cut fraud losses", body)) == body.count("cut fraud losses"), (name, body)
            if step["lint"]:
                assert step["lint"]["score"] >= 88, (name, step["day"], step["lint"]["issues"])
    assert seq["hooks_used"] and all(h["hook"] for h in seq["hooks_used"])


def test_sequence_without_evidence_says_so_and_does_not_invent_a_trigger():
    bare = {"ok": True, "name": "Riskly Pvt. Ltd.", "domain": "riskly.in"}
    seq = outreach.build_sequence(bare, FULL_OFFER, "trigger_based", first_name="Dev")
    first, second = seq["steps"]
    assert seq["hooks_used"] == [] and "no evidence-backed hook" in seq["warnings"][0]
    assert first["unfilled"] == ["hook"] and first["subject"] == "idea for Riskly"
    assert "on the agenda" not in first["body"]  # no trigger, so no "that usually puts ..." line
    assert second["body"].count("Series B lender") == 1  # the proof point is not repeated as a second hook
    assert second["body"].startswith("Hi Dev, following up on my last note.")

    weak = {**bare, "tech": [{"name": "Stripe", "category": "payments", "evidence": "js.stripe.com"}]}
    seq = outreach.build_sequence(weak, FULL_OFFER, "trigger_based", first_name="Dev")
    assert "weaker hook" in seq["warnings"][0] and "on the agenda" not in seq["steps"][0]["body"]


def test_display_name_and_lowercasing_rules():
    assert [outreach.display_name(n) for n in ("Acme Pay Inc.", "Riskly Pvt. Ltd.", "Zeta GmbH", "Co", "Stripe")] == \
        ["Acme Pay", "Riskly", "Zeta", "Co", "Stripe"]
    assert outreach._lower_first("A Series B lender cut losses") == "a Series B lender cut losses"
    assert outreach._lower_first("Razorpay cut losses") == "Razorpay cut losses"
    assert outreach._lower_first("AI teams ship faster") == "AI teams ship faster"


def test_follow_up_lint_allows_short_notes():
    body = "Hi Priya, following up on my note. Is this a priority for your team this quarter?"
    assert outreach.lint_email("re: hiring", body, "followup")["issues"] == []
    assert any("cold emails" in i for i in outreach.lint_email("re: hiring", body, "cold")["issues"])
