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
