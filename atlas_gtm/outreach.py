"""Sales outreach without LLM tokens: evidence-backed personalization hooks, sequence templates
with merge fields, and an email linter. Atlas never sends email - it produces drafts."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from pydantic import BaseModel, Field

_EVENT_HOOKS = ("change", "hiring", "news")  # hooks about something that happened, not something that is


class Offer(BaseModel):
    """What you sell. Used to fill sequence templates."""

    product: str
    value_prop: str = Field(description="One line: the outcome you deliver, e.g. 'cut chargebacks 30%'")
    proof_point: str = Field("", description="Customer result or credibility line")
    cta: str = Field("Worth a 15-minute look next week?", description="The ask")
    sender_name: str = ""
    sender_company: str = ""
    pain: str = Field("", description="The problem you solve, in the buyer's words, e.g. 'chargeback disputes'")


# Templates. {{value_prop}} is a verb phrase ("cut chargebacks 30%"), so it always follows "to", "want to"
# or "helps". Fields ending in _line are whole optional sentences that drop out when there is nothing to say.
SEQUENCES: dict[str, list[dict]] = {
    "cold_4_step": [
        {"day": 0, "channel": "email", "subject": "{{hook_short}}",
         "body": "Hi {{first_name}},\n\n{{hook}}\n\nTeams like {{company}} usually come to us when they want to "
                 "{{value_prop}}. {{proof_point}}\n\n{{cta}}\n\n{{sender_name}}"},
        {"day": 3, "channel": "email", "subject": "re: {{hook_short}}",
         "body": "Hi {{first_name}}, {{follow_up_line}}\n\nIs it a priority for your team to {{value_prop}} this "
                 "quarter? If not, just say so and I'll close the loop.\n\n{{sender_name}}"},
        {"day": 7, "channel": "linkedin", "subject": "",
         "body": "Hi {{first_name}} - I work with {{segment_teams}} on {{product}}.{{saw_line}} Would be good to connect."},
        {"day": 12, "channel": "email", "subject": "closing the loop",
         "body": "Hi {{first_name}}, you've been quiet, so the timing is probably off and this is my last note. "
                 "If your team later needs to {{value_prop}}, a reply to this thread reaches me.\n\n"
                 "Should I check back with you next quarter?\n\n{{sender_name}}"},
    ],
    "trigger_based": [
        {"day": 0, "channel": "email", "subject": "{{hook_short}}",
         "body": "Hi {{first_name}},\n\n{{hook}}{{pain_line}}\n\n{{product}} helps {{segment_teams}} "
                 "{{value_prop}}. {{proof_point}}\n\n{{cta}}\n\n{{sender_name}}"},
        {"day": 4, "channel": "email", "subject": "re: {{hook_short}}",
         "body": "Hi {{first_name}}, {{follow_up_line}}\n\n{{proof_offer_line}}Would a short call help you decide "
                 "whether this fits {{company}}?\n\n{{sender_name}}"},
    ],
    "linkedin_connect": [
        {"day": 0, "channel": "linkedin", "subject": "",
         "body": "Hi {{first_name}} - I help {{segment_teams}} {{value_prop}}.{{saw_line}} Open to connecting?"},
    ],
}

_MERGE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_OPTIONAL_FIELDS = {"pain_line", "saw_line", "proof_offer_line", "proof_point"}  # may render as ""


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
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"(?<=\S)[ \t]{2,}", " ", text)  # an empty optional field can leave a double space
    return text.strip(), sorted(set(missing))


# On most websites, so they say nothing about the account.
_HOOK_TECH = {"payments", "marketing-automation", "crm", "abm", "chat", "ecommerce", "analytics"}
_UBIQUITOUS_TECH = {"Google Analytics", "Google Tag Manager", "Facebook Pixel", "Meta Pixel", "Hotjar", "Microsoft Clarity"}


# Sentence openers that are safe to lowercase mid-sentence. Anything else may be a name ("Acme cut ...").
_LOWERABLE = {"a", "an", "the", "our", "one", "we", "most", "many", "over", "after", "in", "on", "at", "since",
              "customers", "teams", "companies", "clients", "users", "more", "nearly", "about", "every", "some"}
_LEGAL_SUFFIX = re.compile(r",?\s+(inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|gmbh|ag|"
                           r"s\.?a\.?|plc|pte\.?\s+ltd|pvt\.?\s+ltd|private\s+limited|pty\.?\s+ltd|b\.?v|oy|ab)\.?$", re.I)


def _lower_first(text: str) -> str:
    """Lowercase a leading common word for mid-sentence use; names and acronyms are left alone."""
    first = text.split(" ", 1)[0]
    if first.lower() in _LOWERABLE and first[:1].isupper() and not first[1:2].isupper():
        return text[0].lower() + text[1:]
    return text


def display_name(name: str) -> str:
    """How you would say the company's name in an email: 'Acme Pay Inc.' -> 'Acme Pay'."""
    short = _LEGAL_SUFFIX.sub("", (name or "").strip()).strip(" ,")
    return short or (name or "").strip()


CHANGE_HOOK_MAX_AGE_DAYS = 45  # an old change is not a trigger any more


def _when(since: str, at: str) -> str:
    """'in the last 3 weeks' for the gap between two ISO timestamps."""
    try:
        days = (datetime.fromisoformat(at.replace("Z", "+00:00")) - datetime.fromisoformat(since.replace("Z", "+00:00"))).days
    except ValueError:
        return "recently"
    if days < 2:
        return "in the last day"
    if days < 14:
        return f"in the last {days} days"
    return f"in the last {round(days / 7)} weeks" if days < 60 else f"in the last {round(days / 30)} months"


def _change_hooks(name: str, record: dict) -> list[dict]:
    """Openers from what account_changes saw change: the strongest triggers we have, while they are fresh."""
    try:
        seen = datetime.fromisoformat(str(record.get("at", "")).replace("Z", "+00:00"))
    except ValueError:
        return []
    if (datetime.now(timezone.utc) - seen).days > CHANGE_HOOK_MAX_AGE_DAYS:
        return []
    when = _when(record.get("since", ""), record["at"])
    evidence = f"Atlas snapshots {record.get('since', '')[:10]} vs {record['at'][:10]}"
    hooks = []
    pricing = [c["change"] for c in record.get("changes") or [] if c["kind"] == "pricing"]
    for c in record.get("changes") or []:
        if c["kind"] == "hiring" and c.get("department") and c.get("to", 0) > c.get("from", 0):
            hooks.append({"hook": f"Noticed {name}'s open {c['department']} roles went from {c['from']} to {c['to']} {when}.",
                          "hook_short": f"{name}'s {c['department']} hiring", "evidence": evidence, "type": "change"})
        elif c["kind"] == "tech" and c["change"].startswith("started") and c.get("category") in _HOOK_TECH:
            hooks.append({"hook": f"Saw {name} added {c['tech']} to the site {when}.",
                          "hook_short": f"{name} + {c['tech']}", "evidence": evidence, "type": "change"})
    if pricing:  # one hook for the pricing page, however many things moved on it
        hooks.append({"hook": f"Noticed {name} changed its pricing {when} ({'; '.join(pricing)}).",
                      "hook_short": f"{name}'s pricing change", "evidence": evidence, "type": "change"})
    return hooks[:2]


def personalization_hooks(profile: dict, news: list[dict] | None = None) -> list[dict]:
    """Deterministic, evidence-backed opening lines from an enrichment profile (+ optional news results)."""
    hooks: list[dict] = []
    name = display_name(profile.get("name") or "") or profile.get("domain", "your team")
    hooks.extend(_change_hooks(name, profile.get("last_changes") or {}))
    hiring = profile.get("hiring") or {}
    if hiring.get("open_roles"):
        by = hiring.get("by_department", {})
        top_dept, n = next(((d, c) for d, c in by.items() if d != "other"), ("", 0))
        src = f"{hiring.get('ats')} job board"
        if not hiring.get("board_verified", True):
            src += " (matched by a guessed token: confirm it is this company's board)"
        if top_dept and n >= 2:
            hooks.append({"hook": f"Noticed {name} has {n} open {top_dept} roles right now.",
                          "hook_short": f"{name}'s {top_dept} hiring", "evidence": src, "type": "hiring"})
        for sig in hiring.get("signals", [])[:2]:
            hooks.append({"hook": f"Looks like {name} is {sig}.", "hook_short": f"{name} is {sig.split(' (')[0]}",
                          "evidence": src, "type": "hiring"})
    for t in profile.get("tech", [])[:12]:
        if t["category"] in _HOOK_TECH and t["name"] not in _UBIQUITOUS_TECH:
            hooks.append({"hook": f"Saw {name} runs {t['name']} on the site.", "hook_short": f"{name} + {t['name']}",
                          "evidence": f"site HTML ({t['evidence']})", "type": "technographic"})
    pricing = profile.get("pricing") or {}
    if pricing.get("usage_based"):
        hooks.append({"hook": f"{name}'s pricing is usage-based, which usually makes cost predictability a hot topic.",
                      "hook_short": f"{name}'s usage-based pricing", "evidence": (profile.get("pages") or {}).get("pricing"), "type": "pricing"})
    if pricing.get("free_plan") and "sales-led" in (profile.get("gtm_motion") or []):
        hooks.append({"hook": f"{name} runs a free plan plus sales-assisted deals - a classic PLG-to-enterprise motion.",
                      "hook_short": f"{name}'s PLG + sales motion", "evidence": (profile.get("pages") or {}).get("pricing"), "type": "gtm"})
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
    if sequence == "trigger_based":  # open with an event (hiring, news), not with a script tag on the site
        hooks = sorted(hooks, key=lambda h: h["type"] not in _EVENT_HOOKS)
    company = display_name(profile.get("name") or "") or profile.get("domain") or ""
    h1 = hooks[0] if hooks else None
    h2 = hooks[1] if len(hooks) > 1 else None
    proof = offer.proof_point.strip()
    topic = h1["hook_short"] if h1 else f"idea for {company}"
    is_event = bool(h1) and h1["type"] in _EVENT_HOOKS
    fields = {
        "first_name": first_name or "{{first_name}}",
        "company": company,
        "hook": h1["hook"] if h1 else "", "hook_short": topic,
        "product": offer.product, "value_prop": offer.value_prop.strip().rstrip("."), "proof_point": proof,
        "cta": offer.cta, "sender_name": offer.sender_name, "segment": segment, "pain": pain,
        "segment_teams": f"{segment} teams" if segment else "teams like yours",
        # optional sentences: drop out cleanly instead of leaving a raw merge field or a repeated line
        "follow_up_line": f"one more thought: {h2['hook']}" if h2
        else f"following up on my note about {_lower_first(topic)}." if h1 else "following up on my last note.",
        "saw_line": f" Saw {_lower_first(topic)}." if h1 else "",
        "pain_line": f" That usually puts {pain} on the agenda." if pain and is_event else "",
        "proof_offer_line": f"Happy to share how {_lower_first(proof.rstrip('.'))}. " if proof else "",
    }
    steps = []
    for step in SEQUENCES[sequence]:
        subject, m1 = render(step["subject"], fields)
        body, m2 = render(step["body"], fields)
        steps.append({**{k: step[k] for k in ("day", "channel")}, "subject": subject, "body": body,
                      "unfilled": sorted(set(m1 + m2) - {"first_name"}),
                      "lint": lint_email(subject, body, "cold" if step["day"] == 0 else "followup")
                      if step["channel"] == "email" else None})
    warnings = []
    if not hooks:
        warnings.append("no evidence-backed hook found for this account: the drafts are not personalised, "
                        "so write the opening line yourself")
    elif sequence == "trigger_based" and not is_event:
        warnings.append("no trigger event (hiring, news) found; the opener uses a weaker hook")
    return {"ok": True, "sequence": sequence, "hooks_used": [h for h in (h1, h2) if h], "all_hooks": hooks,
            "steps": steps, "warnings": warnings,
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
    if kind == "followup" and not 15 <= len(words) <= 120:
        issues.append(f"body is {len(words)} words; follow-ups work best short, around 20-80")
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
