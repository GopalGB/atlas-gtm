"""Sales outreach without LLM tokens: evidence-backed personalization hooks, sequence templates
with merge fields, and an email linter. Atlas never sends email - it produces drafts."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field


class Offer(BaseModel):
    """What you sell. Used to fill sequence templates."""

    product: str
    value_prop: str = Field(description="One line: the outcome you deliver, e.g. 'cut chargebacks 30%'")
    proof_point: str = Field("", description="Customer result or credibility line")
    cta: str = Field("Worth a 15-minute look next week?", description="The ask")
    sender_name: str = ""
    sender_company: str = ""
    pain: str = Field("", description="The problem you solve, in the buyer's words, e.g. 'chargeback disputes'")


SEQUENCES: dict[str, list[dict]] = {
    "cold_4_step": [
        {"day": 0, "channel": "email", "subject": "{{hook_short}}",
         "body": "Hi {{first_name}},\n\n{{hook}}\n\nTeams like {{company}} usually come to us when they want to "
                 "{{value_prop}}. {{proof_point}}\n\n{{cta}}\n\n{{sender_name}}"},
        {"day": 3, "channel": "email", "subject": "re: {{hook_short}}",
         "body": "Hi {{first_name}}, one more thought: {{hook_2}}\n\nIf {{value_prop}} isn't a priority right now, "
                 "just say so and I'll close the loop.\n\n{{sender_name}}"},
        {"day": 7, "channel": "linkedin", "subject": "",
         "body": "Hi {{first_name}} - I work with {{segment_teams}} on {{product}}. Saw {{hook_short_lower}}; would be good to connect."},
        {"day": 12, "channel": "email", "subject": "closing the loop",
         "body": "Hi {{first_name}}, I haven't heard back so I'll assume the timing is off. If {{value_prop}} becomes "
                 "a priority at {{company}}, I'm one reply away.\n\n{{sender_name}}"},
    ],
    "trigger_based": [
        {"day": 0, "channel": "email", "subject": "{{hook_short}}",
         "body": "Hi {{first_name}},\n\n{{hook}}{{pain_line}}\n\n{{product}} helps "
                 "{{value_prop}}. {{proof_point}}\n\n{{cta}}\n\n{{sender_name}}"},
        {"day": 4, "channel": "email", "subject": "re: {{hook_short}}",
         "body": "{{first_name}}, one more data point: {{hook_2}}\n\nHappy to share how {{proof_point_short}}.\n\n{{sender_name}}"},
    ],
    "linkedin_connect": [
        {"day": 0, "channel": "linkedin", "subject": "",
         "body": "Hi {{first_name}} - {{hook_short}} caught my eye. I help {{segment_teams}} {{value_prop}}. Open to connecting?"},
    ],
}

_MERGE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_OPTIONAL_FIELDS = {"pain_line"}  # may render as "" without counting as unfilled


def render(template: str, fields: dict) -> tuple[str, list[str]]:
    missing: list[str] = []

    def sub(m: re.Match) -> str:
        key = m.group(1)
        val = fields.get(key)
        if val is None or (val == "" and key not in _OPTIONAL_FIELDS):
            missing.append(key)
            return m.group(0)
        return str(val)

    text = _MERGE.sub(sub, template)
    text = re.sub(r"[ \t]+\n", "\n", text).strip()
    return text, sorted(set(missing))


# On most websites, so they say nothing about the account.
_UBIQUITOUS_TECH = {"Google Analytics", "Google Tag Manager", "Facebook Pixel", "Meta Pixel", "Hotjar", "Microsoft Clarity"}


def _lower_first(text: str) -> str:
    """Lowercase the first letter for mid-sentence use, keeping acronyms and proper nouns elsewhere."""
    if len(text) > 1 and text[0].isupper() and not text[1].isupper():
        return text[0].lower() + text[1:]
    return text


def personalization_hooks(profile: dict, news: list[dict] | None = None) -> list[dict]:
    """Deterministic, evidence-backed opening lines from an enrichment profile (+ optional news results)."""
    hooks: list[dict] = []
    name = profile.get("name") or profile.get("domain", "your team")
    hiring = profile.get("hiring") or {}
    if hiring.get("open_roles"):
        by = hiring.get("by_department", {})
        top_dept, n = next(((d, c) for d, c in by.items() if d != "other"), ("", 0))
        src = f"{hiring.get('ats')} job board"
        if top_dept and n >= 2:
            hooks.append({"hook": f"Noticed {name} has {n} open {top_dept} roles right now.",
                          "hook_short": f"{name}'s {top_dept} hiring", "evidence": src, "type": "hiring"})
        for sig in hiring.get("signals", [])[:2]:
            hooks.append({"hook": f"Looks like {name} is {sig}.", "hook_short": sig.split(" (")[0], "evidence": src, "type": "hiring"})
    for t in profile.get("tech", [])[:12]:
        if t["category"] in {"payments", "marketing-automation", "crm", "abm", "chat", "ecommerce", "analytics"} \
                and t["name"] not in _UBIQUITOUS_TECH:
            hooks.append({"hook": f"Saw {name} runs {t['name']} on the site.", "hook_short": f"{name} + {t['name']}",
                          "evidence": f"site HTML ({t['evidence']})", "type": "technographic"})
    pricing = profile.get("pricing") or {}
    if pricing.get("usage_based"):
        hooks.append({"hook": f"{name}'s pricing is usage-based, which usually makes cost predictability a hot topic.",
                      "hook_short": "usage-based pricing", "evidence": (profile.get("pages") or {}).get("pricing"), "type": "pricing"})
    if pricing.get("free_plan") and "sales-led" in (profile.get("gtm_motion") or []):
        hooks.append({"hook": f"{name} runs a free plan plus sales-assisted deals - a classic PLG-to-enterprise motion.",
                      "hook_short": "PLG + sales motion", "evidence": (profile.get("pages") or {}).get("pricing"), "type": "gtm"})
    for item in (news or [])[:3]:
        if item.get("title"):
            hooks.append({"hook": f"Saw the news: \"{item['title']}\".", "hook_short": item["title"][:60],
                          "evidence": item.get("url"), "type": "news"})
    return hooks


def build_sequence(profile: dict, offer: Offer, sequence: str = "cold_4_step", first_name: str = "",
                   segment: str = "", pain: str = "", news: list[dict] | None = None) -> dict:
    if sequence not in SEQUENCES:
        return {"ok": False, "error": f"unknown sequence; choose from {list(SEQUENCES)}"}
    pain = pain or offer.pain
    hooks = personalization_hooks(profile, news)
    h1 = hooks[0] if hooks else {"hook": "", "hook_short": f"idea for {profile.get('name', '')}"}
    h2 = hooks[1] if len(hooks) > 1 else {"hook": "", "hook_short": ""}
    fields = {
        "first_name": first_name or "{{first_name}}",
        "company": profile.get("name") or profile.get("domain"),
        "hook": h1["hook"], "hook_short": h1["hook_short"], "hook_short_lower": _lower_first(h1["hook_short"]),
        "hook_2": h2["hook"] or offer.proof_point,
        "product": offer.product, "value_prop": offer.value_prop, "proof_point": offer.proof_point,
        "proof_point_short": _lower_first(offer.proof_point.rstrip(".")), "cta": offer.cta,
        "sender_name": offer.sender_name, "segment": segment, "pain": pain,
        # optional phrases: drop cleanly instead of leaving a raw merge field
        "pain_line": f" When that happens, {pain} tends to follow." if pain else "",
        "segment_teams": f"{segment} teams" if segment else "teams like yours",
    }
    steps = []
    for step in SEQUENCES[sequence]:
        subject, m1 = render(step["subject"], fields)
        body, m2 = render(step["body"], fields)
        steps.append({**{k: step[k] for k in ("day", "channel")}, "subject": subject, "body": body,
                      "unfilled": sorted(set(m1 + m2) - {"first_name"}),
                      "lint": lint_email(subject, body) if step["channel"] == "email" else None})
    return {"ok": True, "sequence": sequence, "hooks_used": [h1, h2] if hooks else [], "all_hooks": hooks, "steps": steps,
            "note": "Drafts only. Review every claim, fill unfilled fields, and add an opt-out line where required."}


SPAM_TRIGGERS = ["act now", "100% free", "guarantee", "risk-free", "no obligation", "limited time", "click here",
                 "buy now", "urgent", "winner", "cash", "earn money", "double your", "miracle", "once in a lifetime",
                 "exclusive deal", "special promotion", "this isn't spam", "dear friend", "increase sales", "lowest price"]


def lint_email(subject: str, body: str, kind: str = "cold") -> dict:
    issues: list[str] = []
    words = re.findall(r"[A-Za-z']+", body)
    sw = len(subject.split())
    if len(subject) > 60 or sw > 9:
        issues.append(f"subject is long ({len(subject)} chars / {sw} words); aim for <=7 words")
    if subject.isupper() or subject.count("!") > 0:
        issues.append("subject uses caps or '!'")
    if kind == "cold" and not 40 <= len(words) <= 160:
        issues.append(f"body is {len(words)} words; cold emails perform best around 50-125")
    low = (subject + " " + body).lower()
    hits = [t for t in SPAM_TRIGGERS if t in low]
    if hits:
        issues.append(f"spam-trigger phrases: {hits}")
    links = len(re.findall(r"https?://", body))
    if links > 2:
        issues.append(f"{links} links; keep cold emails to 0-1")
    unresolved = _MERGE.findall(subject + body)
    if unresolved:
        issues.append(f"unfilled merge fields: {sorted(set(unresolved))}")
    you = len(re.findall(r"\byou(r|rs)?\b", low))
    we = len(re.findall(r"\b(we|our|us|i)\b", low))
    if we > you + 2:
        issues.append(f"self-focused ({we}x we/our/I vs {you}x you/your)")
    if "?" not in body:
        issues.append("no question / clear CTA")
    if body.count("!") > 1:
        issues.append("multiple exclamation marks")
    caps = [w for w in words if len(w) > 3 and w.isupper()]
    if caps:
        issues.append(f"ALL-CAPS words: {caps[:5]}")
    score = max(0, 100 - 12 * len(issues))
    return {"score": score, "words": len(words), "issues": issues,
            "compliance": "Marketing email needs a working opt-out and sender identity (CAN-SPAM); in the EU/UK check "
                          "GDPR/PECR lawful basis before emailing individuals."}
