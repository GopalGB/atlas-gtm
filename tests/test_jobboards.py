"""Job-board readers against the response shapes each system documents (or, for BambooHR and Workday,
the JSON its careers page loads). None of these run against the live services."""

import json

from atlas_gtm import jobboards, leads
from atlas_gtm.http import Response
from atlas_gtm.leads import ICP


def serve_json(isolated, url, data):
    isolated.serve(url, json.dumps(data), content_type="application/json")


def test_boards_are_found_in_site_html_and_vendor_pages_are_not_tenants():
    html = """
      <a href="https://boards.greenhouse.io/acmepay">Jobs</a> <a href="https://job-boards.greenhouse.io/acmepay/jobs/1">Role</a>
      <a href="https://jobs.smartrecruiters.com/AcmePay/744000-engineer">SR</a>
      <a href="https://acmepay.recruitee.com/o/sales">Recruitee</a> <a href="https://docs.recruitee.com/reference">docs</a>
      <a href="https://acme-pay.jobs.personio.de/job/42">Personio</a>
      <a href="https://acmepay.bamboohr.com/careers">Bamboo</a> <a href="https://www.bamboohr.com/careers">vendor</a>
      <a href="https://acme.wd5.myworkdayjobs.com/en-US/External_Careers/job/Pune/Engineer_R1">Workday</a>
      <script src="https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External_Careers/jobs"></script>
    """
    assert jobboards.find_boards(html) == [
        ("greenhouse", "acmepay"), ("smartrecruiters", "AcmePay"), ("recruitee", "acmepay"),
        ("personio", "acme-pay.de"), ("bamboohr", "acmepay"), ("workday", "acme.wd5/External_Careers")]
    assert jobboards.find_boards("<p>We use Workday and Greenhouse internally.</p>") == []
    # "Careers" is the most common Workday site name; it is a tenant's site, unlike careers.recruitee.com
    assert jobboards.find_boards('<a href="https://bigco.wd5.myworkdayjobs.com/en-US/Careers">Jobs</a>'
                                 '<a href="https://careers.recruitee.com/">Work at Recruitee</a>') == [
        ("workday", "bigco.wd5/Careers")]


def test_smartrecruiters_reads_total_and_company(isolated):
    serve_json(isolated, "https://api.smartrecruiters.com/v1/companies/AcmePay/postings?limit=100", {
        "offset": 0, "limit": 100, "totalFound": 240, "content": [
            {"id": "744000", "name": "Account Executive", "company": {"identifier": "AcmePay", "name": "Acme Pay"},
             "releasedDate": "2026-12-01T09:00:00.000Z", "location": {"city": "Pune", "country": "in", "remote": False},
             "department": {"id": "1", "label": "Sales"}},
            {"id": "744001", "name": "Risk Analyst", "company": {"identifier": "AcmePay", "name": "Acme Pay"},
             "location": {"fullLocation": "London, United Kingdom"}, "function": {"label": "Risk"}}]})
    board, err = jobboards.read_board("smartrecruiters", "AcmePay")
    assert err is None and board.total == 240 and board.company == "Acme Pay"
    assert board.jobs[0] == {"title": "Account Executive", "location": "Pune, IN", "team": "Sales",
                             "url": "https://jobs.smartrecruiters.com/AcmePay/744000", "updated": "2026-12-01T09:00:00.000Z"}
    assert board.jobs[1]["location"] == "London, United Kingdom" and board.jobs[1]["team"] == "Risk"


def test_recruitee_personio_and_bamboohr(isolated):
    serve_json(isolated, "https://acmepay.recruitee.com/api/offers", {"offers": [
        {"title": "SDR", "department": "Sales", "location": "Amsterdam, Netherlands", "status": "published",
         "careers_url": "https://acmepay.recruitee.com/o/sdr", "published_at": "2026-11-20", "company_name": "Acme Pay B.V."},
        {"title": "Old role", "status": "archived"}]})
    board, _ = jobboards.read_board("recruitee", "acmepay")
    assert [j["title"] for j in board.jobs] == ["SDR"] and board.company == "Acme Pay B.V."

    isolated.serve("https://acme-pay.jobs.personio.de/xml", content_type="text/xml", text="""<?xml version="1.0"?>
      <workzag-jobs><position><id>42</id><office>Munich</office><department>Engineering</department>
      <name>Backend Engineer</name><createdAt>2026-10-01T08:00:00+00:00</createdAt></position></workzag-jobs>""")
    board, _ = jobboards.read_board("personio", "acme-pay.de")
    assert board.jobs == [{"title": "Backend Engineer", "location": "Munich", "team": "Engineering",
                           "url": "https://acme-pay.jobs.personio.de/job/42", "updated": "2026-10-01T08:00:00+00:00"}]

    serve_json(isolated, "https://acmepay.bamboohr.com/careers/list", {"meta": {"totalCount": 1}, "result": [
        {"id": "25", "jobOpeningName": "Controller", "departmentLabel": "Finance", "location": {"city": "Austin", "state": "Texas"}}]})
    board, _ = jobboards.read_board("bamboohr", "acmepay")
    assert board.jobs[0]["location"] == "Austin, Texas" and board.jobs[0]["url"].endswith("/careers/25")


def test_workday_pages_through_the_careers_feed_and_respects_robots(isolated):
    url = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External_Careers/jobs"

    def page(payload):
        start = payload["offset"]
        posts = [{"title": f"Engineer {i}", "externalPath": f"/job/Pune/Engineer_R{i}", "locationsText": "Pune",
                  "postedOn": "Posted Today"} for i in range(start, min(start + 20, 130))]
        # like the real endpoint, only the first page reports the total
        body = {"total": 130 if start == 0 else 0, "jobPostings": posts}
        return Response(url=url, status=200, ok=True, text=json.dumps(body), content_type="application/json")

    isolated.post_replies[url] = page
    board, err = jobboards.read_board("workday", "acme.wd5/External_Careers")
    assert err is None and board.total == 130 and len(board.jobs) == 60
    assert [p["offset"] for _, p in isolated.posts] == [0, 20, 40] and all(p["limit"] == 20 for _, p in isolated.posts)
    assert board.jobs[0]["url"] == "https://acme.wd5.myworkdayjobs.com/External_Careers/job/Pune/Engineer_R0"

    isolated.robots_blocked.add(url)
    assert jobboards.read_board("workday", "acme.wd5/External_Careers") == (None, "workday: disallowed by robots.txt")


def test_an_unrecognised_answer_is_unknown_never_zero_roles(isolated):
    site = ('<html><head><title>Riskly</title></head><body><main><p>Riskly helps lenders.</p>'
            '<a href="https://jobs.smartrecruiters.com/Riskly">Careers</a></main></body></html>')
    isolated.serve("https://riskly.in", site)
    # 200 OK, but not the documented shape (a renamed field, an HTML error page, a login wall ...)
    serve_json(isolated, "https://api.smartrecruiters.com/v1/companies/Riskly/postings?limit=100", {"items": []})
    assert jobboards.read_board("smartrecruiters", "Riskly") == (None, "smartrecruiters: unreadable response")
    profile = leads.enrich_company("riskly.in")
    assert profile["hiring"]["ats"] is None and "unreadable response" in profile["hiring"]["note"]
    scored = leads.score_company(profile, ICP(hiring_departments=["sales"]))
    assert scored["components"]["hiring"] == leads.NEUTRAL and scored["missing_data"] == ["hiring data"]

    isolated.serve("https://acme-pay.jobs.personio.de/xml", "<html><body>Sign in</body></html>", content_type="text/html")
    assert jobboards.read_board("personio", "acme-pay.de") == (None, "personio: unreadable response")
    serve_json(isolated, "https://boards-api.greenhouse.io/v1/boards/riskly/jobs", {"error": "rate limited"})
    assert jobboards.read_board("greenhouse", "riskly")[1] == "greenhouse: unreadable response"


def test_guessed_greenhouse_board_is_confirmed_by_the_name_it_is_registered_under(isolated):
    jobs = {"jobs": [{"title": f"Account Executive {i}", "absolute_url": "https://boards.greenhouse.io/apollo/jobs/1",
                      "location": {"name": "Austin"}} for i in range(3)]}
    serve_json(isolated, "https://boards-api.greenhouse.io/v1/boards/apollo/jobs", jobs)

    serve_json(isolated, "https://boards-api.greenhouse.io/v1/boards/apollo", {"name": "Apollo GraphQL"})
    other = leads.hiring_signals("apollo.io", company="Apollo.io")
    assert other["board_verified"] is False and other["board_company"] == "Apollo GraphQL" and "guessing" in other["note"]

    serve_json(isolated, "https://boards-api.greenhouse.io/v1/boards/apollo", {"name": "Apollo.io, Inc."})
    same = leads.hiring_signals("apollo.io", company="Apollo.io")
    assert same["board_verified"] is True and "note" not in same


def test_large_board_reports_the_real_total_and_says_what_was_sampled(isolated):
    site = ('<html><head><title>Acme</title></head><body><main><p>Acme makes payments simple for everyone.</p>'
            '<a href="https://jobs.smartrecruiters.com/Acme">Careers</a></main></body></html>')
    isolated.serve("https://acme.com", site)
    serve_json(isolated, "https://api.smartrecruiters.com/v1/companies/Acme/postings?limit=100", {
        "totalFound": 412, "content": [{"id": str(i), "name": "Sales Development Representative",
                                        "location": {"city": "Austin", "country": "us"}} for i in range(100)]})
    h = leads.enrich_company("acme.com")["hiring"]
    assert h["open_roles"] == 412 and h["by_department"] == {"sales": 100} and h["board_verified"]
    assert h["note"] == "departments, locations and signals are from the first 100 of 412 roles"
