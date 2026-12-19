"""Public job boards: find the board a company links to and read its open roles.

Nine applicant-tracking systems are covered. Greenhouse, Lever, Ashby, Workable, SmartRecruiters,
Recruitee and Personio publish documented feeds for exactly this use. BambooHR and Workday have no
documented feed, so Atlas reads the JSON their own careers pages load, and checks robots.txt first.

Every reader is strict about the response shape. An answer we do not recognise is an error, never
"zero open roles": a wrong zero would count against a company that may be hiring.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from .http import fetcher


@dataclass
class Board:
    ats: str
    token: str
    jobs: list[dict] = field(default_factory=list)  # title, location, team, url, updated
    total: int = 0  # open roles on the board; more than len(jobs) when only the first pages were read
    company: str = ""  # the board's own company name, when the feed gives one


# How a board shows up in a company's HTML. Each pattern captures the board token.
_PATTERNS = {
    "greenhouse": re.compile(r"(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)"),
    "lever": re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)"),
    "ashby": re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"),
    "workable": re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)"),
    "smartrecruiters": re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)"),
    "recruitee": re.compile(r"(?<![\w.-])([a-z0-9][a-z0-9-]*)\.recruitee\.com", re.I),
    "personio": re.compile(r"(?<![\w.-])([a-z0-9][a-z0-9-]*)\.jobs\.personio\.(de|com)", re.I),
    "bamboohr": re.compile(r"(?<![\w.-])([a-z0-9][a-z0-9-]*)\.bamboohr\.com/(?:careers|jobs|hiring)", re.I),
    "workday": re.compile(r"(?<![\w.-])([a-z0-9][a-z0-9_-]*)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)"),
}
# Subdomains that belong to the vendor, not to a customer (docs.recruitee.com, www.bamboohr.com ...).
_NOT_A_TENANT = {"www", "app", "api", "docs", "help", "support", "blog", "auth", "cdn", "careers", "static",
                 "embed", "oneclick-ui"}
GUESSABLE = ("greenhouse", "lever", "ashby")  # boards worth trying with the domain name as the token


def find_boards(html: str) -> list[tuple[str, str]]:
    """(ats, token) for every job board linked from this HTML, in the order the systems are listed above."""
    found: list[tuple[str, str]] = []
    for ats, pattern in _PATTERNS.items():
        for match in pattern.findall(html or ""):
            if ats == "workday":
                tenant, pod, site = match
                token = f"{tenant}.{pod}/{site}"
                if site == "wday":  # the feed's own path (/wday/cxs/...), not a careers site
                    continue
            elif ats == "personio":
                token = f"{match[0]}.{match[1]}".lower()
            else:
                token = match
            if (ats != "workday" and token.split(".")[0].lower() in _NOT_A_TENANT) or (ats, token) in found:
                continue
            found.append((ats, token))
    return found


def read_board(ats: str, token: str, refresh: bool = False) -> tuple[Board | None, str | None]:
    """(board, error). The board is None when it does not exist (no error) or when the lookup failed
    (error says why). Both differ from a board that exists and lists nothing."""
    try:
        return _READERS[ats](token, refresh)
    except (ValueError, KeyError, TypeError, AttributeError, ET.ParseError):
        return None, f"{ats}: unreadable response"


def _get(ats: str, url: str, refresh: bool, robots: bool = False):
    """(response, error): response is None when the board is missing or the request failed."""
    r = fetcher().get(url, check_robots=robots, max_bytes=40_000_000, refresh=refresh)
    if r.ok:
        return r, None
    return None, None if r.status in (400, 404, 410) else f"{ats}: {r.error}"


def _list(data, key: str) -> list:
    """The list under `key`, or ValueError when the answer is not the shape this feed documents."""
    items = data.get(key) if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError(f"no '{key}' list in the response")
    return items


def _greenhouse(token: str, refresh: bool):
    r, err = _get("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", refresh)
    if r is None:
        return None, err
    jobs = [{"title": j.get("title", ""), "location": (j.get("location") or {}).get("name"),
             "url": j.get("absolute_url"), "updated": j.get("updated_at")} for j in _list(r.json(), "jobs")]
    return Board("greenhouse", token, jobs, len(jobs)), None


def _lever(token: str, refresh: bool):
    r, err = _get("lever", f"https://api.lever.co/v0/postings/{token}?mode=json", refresh)
    if r is None:
        return None, err
    data = r.json()
    if not isinstance(data, list):
        raise ValueError("lever postings should be a list")
    jobs = []
    for j in data:
        cats = j.get("categories") or {}
        jobs.append({"title": j.get("text", ""), "location": cats.get("location"), "team": cats.get("team"),
                     "url": j.get("hostedUrl"), "updated": j.get("createdAt")})
    return Board("lever", token, jobs, len(jobs)), None


def _ashby(token: str, refresh: bool):
    r, err = _get("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{token}", refresh)
    if r is None:
        return None, err
    jobs = [{"title": j.get("title", ""), "location": j.get("location"), "team": j.get("department") or j.get("team"),
             "url": j.get("jobUrl"), "updated": j.get("publishedAt")} for j in _list(r.json(), "jobs")]
    return Board("ashby", token, jobs, len(jobs)), None


def _workable(token: str, refresh: bool):
    r, err = _get("workable", f"https://apply.workable.com/api/v1/widget/accounts/{token}", refresh)
    if r is None:
        return None, err
    data = r.json()
    jobs = [{"title": j.get("title", ""), "location": j.get("city") or j.get("country"), "team": j.get("department"),
             "url": j.get("url"), "updated": j.get("published_on")} for j in _list(data, "jobs")]
    return Board("workable", token, jobs, len(jobs), str(data.get("name") or "")), None


def _smartrecruiters(token: str, refresh: bool):
    r, err = _get("smartrecruiters", f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100", refresh)
    if r is None:
        return None, err
    data = r.json()
    jobs, company = [], ""
    for j in _list(data, "content"):
        loc = j.get("location") or {}
        place = loc.get("fullLocation") or ", ".join(p for p in (loc.get("city"), (loc.get("country") or "").upper()) if p)
        company = company or (j.get("company") or {}).get("name") or ""
        jobs.append({"title": j.get("name", ""), "location": place or None,
                     "team": (j.get("department") or {}).get("label") or (j.get("function") or {}).get("label"),
                     "url": f"https://jobs.smartrecruiters.com/{token}/{j.get('id')}", "updated": j.get("releasedDate")})
    total = data.get("totalFound")
    return Board("smartrecruiters", token, jobs, total if isinstance(total, int) else len(jobs), company), None


def _recruitee(token: str, refresh: bool):
    r, err = _get("recruitee", f"https://{token}.recruitee.com/api/offers/", refresh)
    if r is None:
        return None, err
    offers = [o for o in _list(r.json(), "offers") if o.get("status", "published") == "published"]
    jobs = [{"title": o.get("title", ""), "location": o.get("location") or o.get("city"), "team": o.get("department"),
             "url": o.get("careers_url"), "updated": o.get("published_at") or o.get("created_at")} for o in offers]
    company = next((str(o["company_name"]) for o in offers if o.get("company_name")), "")
    return Board("recruitee", token, jobs, len(jobs), company), None


def _personio(token: str, refresh: bool):
    name, _, tld = token.partition(".")
    base = f"https://{name}.jobs.personio.{tld or 'de'}"
    r, err = _get("personio", f"{base}/xml", refresh)
    if r is None:
        return None, err
    root = ET.fromstring(r.text)
    if root.tag != "workzag-jobs":
        raise ValueError("not a Personio job feed")
    jobs = [{"title": p.findtext("name", ""), "location": p.findtext("office"), "team": p.findtext("department"),
             "url": f"{base}/job/{p.findtext('id', '')}", "updated": p.findtext("createdAt")}
            for p in root.iter("position")]
    return Board("personio", token, jobs, len(jobs)), None


def _bamboohr(token: str, refresh: bool):
    r, err = _get("bamboohr", f"https://{token}.bamboohr.com/careers/list", refresh, robots=True)
    if r is None:
        return None, err
    jobs = []
    for j in _list(r.json(), "result"):
        loc = j.get("location") or j.get("atsLocation") or {}
        place = ", ".join(str(p) for p in (loc.get("city"), loc.get("state") or loc.get("country")) if p)
        jobs.append({"title": j.get("jobOpeningName", ""), "location": place or None, "team": j.get("departmentLabel"),
                     "url": f"https://{token}.bamboohr.com/careers/{j.get('id')}", "updated": None})
    return Board("bamboohr", token, jobs, len(jobs)), None


WORKDAY_PAGE = 20  # the careers site's own page size; the endpoint rejects larger ones
WORKDAY_PAGES = 3


def _workday(token: str, refresh: bool):
    host, _, site = token.partition("/")
    tenant = host.split(".")[0]
    base = f"https://{host}.myworkdayjobs.com"
    url = f"{base}/wday/cxs/{tenant}/{site}/jobs"
    f = fetcher()
    if not f.allowed_by_robots(url):
        return None, "workday: disallowed by robots.txt"
    jobs: list[dict] = []
    total = None
    for page in range(WORKDAY_PAGES):
        r = f.post_json(url, {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": page * WORKDAY_PAGE, "searchText": ""},
                        refresh=refresh)
        if not r.ok:
            if page:  # keep what the first pages gave us
                break
            return None, None if r.status in (400, 404, 410, 422) else f"workday: {r.error}"
        data = r.json()
        postings = _list(data, "jobPostings")
        if total is None:  # only the first page carries the real total
            if not isinstance(data.get("total"), int):
                raise ValueError("no total in the response")
            total = data["total"]
        for j in postings:
            jobs.append({"title": j.get("title", ""), "location": j.get("locationsText"),
                         "url": f"{base}/{site}{j.get('externalPath', '')}", "updated": j.get("postedOn")})
        if len(jobs) >= total or len(postings) < WORKDAY_PAGE:
            break
    return Board("workday", token, jobs, max(total or 0, len(jobs))), None


_READERS = {
    "greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby, "workable": _workable,
    "smartrecruiters": _smartrecruiters, "recruitee": _recruitee, "personio": _personio,
    "bamboohr": _bamboohr, "workday": _workday,
}
SUPPORTED = tuple(_READERS)


def greenhouse_company(token: str) -> str:
    """The company name a Greenhouse board is registered under ('' when it cannot be read)."""
    r, _ = _get("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{token}", refresh=False)
    try:
        return str(r.json().get("name") or "") if r is not None else ""
    except (ValueError, AttributeError):
        return ""
