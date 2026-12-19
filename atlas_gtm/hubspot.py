"""Push enriched accounts to HubSpot companies (CRM v3). The only part of Atlas that writes to a system
you do not own on disk, so it is conservative:

* one company per domain: the record with the same domain is updated, otherwise one is created
* on an existing record, a standard field (name, description, country ...) is only filled when it is
  empty in HubSpot. What a rep typed is never overwritten.
* the score, tier, signals, open roles and tech stack go into `atlas_*` properties that belong to
  Atlas. They are created on the first push if the token may manage company properties, and skipped
  (with a note saying which scope is missing) if it may not.

Token: a private-app token with crm.objects.companies.read and .write. Add
crm.schemas.companies.read and .write to get the atlas_* fields.
"""

from __future__ import annotations

from .config import get_settings
from .store import Workspace

API = "https://api.hubapi.com/crm/v3"
COMPANIES = f"{API}/objects/companies"
PROPERTIES = f"{API}/properties/companies"

ATLAS_PROPERTIES = [
    {"name": "atlas_score", "label": "Atlas ICP score", "type": "number", "fieldType": "number"},
    {"name": "atlas_tier", "label": "Atlas ICP tier", "type": "string", "fieldType": "text"},
    {"name": "atlas_signals", "label": "Atlas buying signals", "type": "string", "fieldType": "textarea"},
    {"name": "atlas_open_roles", "label": "Atlas open roles", "type": "number", "fieldType": "number"},
    {"name": "atlas_tech_stack", "label": "Atlas tech stack", "type": "string", "fieldType": "textarea"},
]
_ATLAS_NAMES = [p["name"] for p in ATLAS_PROPERTIES]
_STANDARD = ["name", "domain", "description", "website", "country", "numberofemployees", "founded_year",
             "linkedin_company_page"]
_COUNTRY = {"IN": "India", "US": "United States", "GB": "United Kingdom", "DE": "Germany", "FR": "France",
            "CA": "Canada", "AU": "Australia", "SG": "Singapore", "AE": "United Arab Emirates", "NL": "Netherlands",
            "ES": "Spain", "IT": "Italy", "SE": "Sweden", "BR": "Brazil", "JP": "Japan", "IE": "Ireland",
            "CH": "Switzerland", "IL": "Israel", "MY": "Malaysia", "ID": "Indonesia", "MX": "Mexico"}


def _fields(acc: dict) -> dict:
    """HubSpot property values for a saved account. Only what Atlas knows; unknowns are left out."""
    p = acc["data"]
    emp = p.get("employees") or {}
    hiring = p.get("hiring") or {}
    out = {
        "name": acc["name"], "domain": acc["domain"], "description": (p.get("description") or "")[:1000],
        "website": p.get("url") or "", "country": _COUNTRY.get(p.get("country") or "", ""),
        # HubSpot wants one number; a range like 51-200 is not one, so only an exact count is sent
        "numberofemployees": emp.get("min") if emp.get("min") and emp.get("min") == emp.get("max") else "",
        "founded_year": str((p.get("facts") or {}).get("foundingDate") or "")[:4],
        "linkedin_company_page": (p.get("socials") or {}).get("linkedin") or "",
        "atlas_score": acc.get("score"), "atlas_tier": acc.get("tier") or "",
        "atlas_signals": "; ".join(hiring.get("signals") or []),
        "atlas_open_roles": hiring.get("open_roles") if hiring.get("ats") else "",
        "atlas_tech_stack": ", ".join(t["name"] for t in p.get("tech") or []),
    }
    return {k: v for k, v in out.items() if v not in ("", None)}


def _ensure_atlas_properties(client) -> tuple[bool, str | None]:
    """(usable, note). Makes sure the atlas_* company properties exist, creating the missing ones."""
    r = client.get(PROPERTIES)
    if r.status_code == 403:
        return False, "atlas_* fields skipped: the token lacks crm.schemas.companies.read"
    if r.status_code >= 300:
        return False, f"atlas_* fields skipped: could not list company properties (HTTP {r.status_code})"
    existing = {p.get("name") for p in r.json().get("results") or []}
    for prop in ATLAS_PROPERTIES:
        if prop["name"] in existing:
            continue
        made = client.post(PROPERTIES, json={**prop, "groupName": "companyinformation"})
        if made.status_code == 403:
            return False, "atlas_* fields skipped: the token lacks crm.schemas.companies.write"
        if made.status_code >= 300 and made.status_code != 409:  # 409: another push created it first
            return False, f"atlas_* fields skipped: could not create {prop['name']} (HTTP {made.status_code})"
    return True, None


def _find(client, domain: str) -> dict | None:
    """The HubSpot company with this domain, if any (domain is HubSpot's own de-dup key)."""
    r = client.post(f"{COMPANIES}/search", json={
        "filterGroups": [{"filters": [{"propertyName": "domain", "operator": "EQ", "value": domain}]}],
        "properties": _STANDARD, "sorts": [], "limit": 1, "after": "0"})
    if r.status_code >= 300:
        raise RuntimeError(f"search failed: HTTP {r.status_code} {r.text[:200]}")
    results = r.json().get("results") or []
    return results[0] if results else None


def push(domains: list[str], *, client=None) -> dict:
    """Upsert enriched companies. HubSpot's search index lags a few seconds behind writes, so a company
    created moments ago by another process may not be found yet."""
    import httpx

    from .leads import root_domain

    token = get_settings().hubspot_token
    if not token:
        return {"ok": False, "error": "HUBSPOT_ACCESS_TOKEN not set"}
    ws = Workspace(get_settings().workspace)
    own = client is None
    client = client or httpx.Client(timeout=20)
    client.headers["Authorization"] = f"Bearer {token}"
    results = []
    try:
        try:
            atlas_ok, note = _ensure_atlas_properties(client)
        except (httpx.HTTPError, ValueError) as e:
            atlas_ok, note = False, f"atlas_* fields skipped: {str(e)[:200]}"
        for d in dict.fromkeys(root_domain(x) for x in domains):  # de-dup, keep order
            acc = ws.get_account(d)
            if not acc:
                results.append({"domain": d, "ok": False, "error": "not enriched yet"})
                continue
            fields = _fields(acc)
            if not atlas_ok:
                fields = {k: v for k, v in fields.items() if k not in _ATLAS_NAMES}
            try:
                existing = _find(client, acc["domain"])
                if existing:
                    have = existing.get("properties") or {}
                    # fill gaps only; the atlas_* fields are ours to refresh
                    fields = {k: v for k, v in fields.items() if k in _ATLAS_NAMES or not have.get(k)}
                    if not fields:
                        results.append({"domain": d, "ok": True, "action": "unchanged", "id": str(existing["id"]), "fields": []})
                        continue
                    r = client.patch(f"{COMPANIES}/{existing['id']}", json={"properties": fields})
                else:
                    r = client.post(COMPANIES, json={"properties": fields})
            except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as e:
                results.append({"domain": d, "ok": False, "error": str(e)[:300]})
                continue
            ok = r.status_code < 300
            results.append({"domain": d, "ok": ok, "status": r.status_code,
                            "action": "updated" if existing else "created",
                            **({"id": r.json().get("id"), "fields": sorted(fields)} if ok else {"error": r.text[:200]})})
    finally:
        if own:
            client.close()
    out: dict = {"results": results, "score_fields": "written" if atlas_ok else note}
    failed = [r["domain"] for r in results if not r["ok"]]
    if failed:
        return {"ok": False, "error": f"{len(failed)} of {len(results)} pushes failed: {', '.join(failed)}", **out}
    return {"ok": True, **out}
