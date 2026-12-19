"""Company facts from Wikidata: headcount, headquarters country, founding year, industry.

Most company sites do not publish their size, so `employees` is usually missing from enrichment.
Wikidata is free, needs no key and records where each figure comes from. The match is by official
website (P856), which is exact: no name guessing. Coverage is the catch. Wikidata knows notable
companies, so a start-up will often come back empty, and that stays "unknown".
"""

from __future__ import annotations

import re

from .http import fetcher

SPARQL_URL = "https://query.wikidata.org/sparql"
_QUERY = """SELECT ?item ?itemLabel ?employees ?asOf ?cc ?hqcc ?inception ?industryLabel WHERE {
  VALUES ?site { %s }
  ?item wdt:P856 ?site .
  OPTIONAL { ?item p:P1128 ?es . ?es ps:P1128 ?employees . OPTIONAL { ?es pq:P585 ?asOf } }
  OPTIONAL { ?item wdt:P17 ?c . ?c wdt:P297 ?cc }
  OPTIONAL { ?item wdt:P159 ?hq . ?hq wdt:P17 ?hc . ?hc wdt:P297 ?hqcc }
  OPTIONAL { ?item wdt:P571 ?inception }
  OPTIONAL { ?item wdt:P452 ?industry }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en" }
} LIMIT 80"""


def _sites(domain: str) -> str:
    """The ways a site's address gets written down as an official website."""
    return " ".join(f"<{scheme}://{host}{slash}>" for scheme in ("https", "http")
                    for host in (domain, f"www.{domain}") for slash in ("", "/"))


def lookup(domain: str, refresh: bool = False) -> tuple[dict | None, str | None]:
    """(facts, error). facts is None when Wikidata has no entity with this official website."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.[a-z]{2,}", domain or ""):
        return None, None
    r = fetcher().get(SPARQL_URL, params={"query": _QUERY % _sites(domain), "format": "json"},
                      headers={"Accept": "application/sparql-results+json"}, check_robots=False, refresh=refresh)
    if not r.ok:
        return None, f"wikidata: {r.error}"
    try:
        rows = r.json()["results"]["bindings"]
    except (ValueError, KeyError, TypeError):
        return None, "wikidata: unreadable response"
    return _best(rows), None


def _best(rows: list[dict]) -> dict | None:
    def val(row: dict, key: str) -> str:
        return (row.get(key) or {}).get("value") or ""

    items: dict[str, dict] = {}
    for row in rows:
        uri = val(row, "item")
        if not uri:
            continue
        it = items.setdefault(uri, {"name": val(row, "itemLabel"), "headcounts": set(), "country": "", "hq": "",
                                    "founded": "", "industries": []})
        if val(row, "employees"):
            try:
                it["headcounts"].add((val(row, "asOf")[:10], int(float(val(row, "employees")))))
            except ValueError:
                pass
        it["hq"] = it["hq"] or val(row, "hqcc").upper()
        it["country"] = it["country"] or val(row, "cc").upper()
        it["founded"] = it["founded"] or val(row, "inception")[:4]
        label = val(row, "industryLabel")
        if label and label not in it["industries"]:
            it["industries"].append(label)
    if not items:
        return None
    # A website can belong to a company and to its product. Prefer the entry that knows the headcount.
    uri, it = max(items.items(), key=lambda kv: (bool(kv[1]["headcounts"]), bool(kv[1]["hq"] or kv[1]["country"])))
    entity = uri.rsplit("/", 1)[-1]
    out = {"source": "wikidata", "entity": entity, "url": f"https://www.wikidata.org/wiki/{entity}", "name": it["name"]}
    if it["headcounts"]:
        as_of, count = max(it["headcounts"])  # the most recently dated figure; undated ones sort first
        out["employees"] = count
        if as_of:
            out["employees_as_of"] = as_of[:4]
    if it["hq"] or it["country"]:
        out["country"] = it["hq"] or it["country"]
    if it["founded"]:
        out["founded"] = it["founded"]
    if it["industries"]:
        out["industries"] = it["industries"][:3]
    return out
