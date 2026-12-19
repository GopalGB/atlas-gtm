from atlas_gtm.extract import organization_facts, parse_html
from atlas_gtm.techstack import detect

from .conftest import fixture


def test_parse_company_page():
    page = parse_html(fixture("acme_home.html"), "https://acmepay.io/")
    assert page.title.startswith("Acme Pay")
    assert "fraud detection API" in page.description
    assert page.site_name == "Acme Pay"
    assert ("h1", "Stop payment fraud before it happens") in page.headings
    assert "sales@acmepay.io" in page.emails and "hello@acmepay.io" in page.emails
    assert page.phones == ["+91 80 1234 5678"]
    assert page.socials["twitter"].endswith("/acmepay") and "github" in page.socials
    assert page.images_total == 2 and page.images_missing_alt == 1
    assert "38%" in page.text and "Book a demo" not in page.text  # nav stripped from main content
    facts = organization_facts(page)
    assert facts["name"] == "Acme Pay Inc." and facts["foundingDate"] == "2019"


def test_detect_tech_stack():
    names = {t["name"] for t in detect(fixture("acme_home.html"), {"server": "cloudflare"})}
    assert {"Stripe", "HubSpot", "Next.js", "Cloudflare"} <= names
    assert "Salesforce" not in names


def test_no_false_positive_from_text_mentions():
    html = "<html><body><p>We integrate with HubSpot, Salesforce and 6sense.</p></body></html>"
    assert detect(html) == []


def test_reference_lists_and_citation_markers_are_dropped():
    from atlas_gtm.extract import parse_html

    html = """<html><body><div id="content">
    <p>Radar scores every payment with machine learning trained across millions of businesses.<sup class="reference">[12]</sup></p>
    <h2>References<span class="mw-editsection">[edit]</span></h2>
    <div class="reflist"><ol class="references"><li>"Stripe debuts Radar" . techcrunch.com .</li></ol></div>
    </div></body></html>"""
    page = parse_html(html, "https://en.wikipedia.org/wiki/Stripe")
    assert "techcrunch.com" not in page.text and "[12]" not in page.text and "[edit]" not in page.text
    assert "Radar scores every payment" in page.text


def test_published_date_from_meta_or_json_ld():
    from atlas_gtm.extract import parse_html

    meta = '<html><head><meta property="article:published_time" content="2026-03-04T10:00:00+05:30"></head><body><p>x</p></body></html>'
    assert parse_html(meta, "https://n.example.com/a").published == "2026-03-04"
    ld = ('<html><head><script type="application/ld+json">{"@type": "NewsArticle", "datePublished": "2025/11/02"}'
          '</script></head><body><p>x</p></body></html>')
    assert parse_html(ld, "https://n.example.com/b").published == "2025-11-02"
    assert parse_html("<html><body><p>Updated March 2026</p></body></html>", "https://n.example.com/c").published == ""


def test_gather_records_the_page_date_as_the_source_date(isolated):
    from atlas_gtm.research import gather

    isolated.overrides["https://n.example.com/a"] = (
        '<html><head><title>Fraud report</title><meta name="date" content="2026-02-10"></head><body><main>'
        "<p>The fraud detection market size reached USD 55.98 billion in 2025, driven by real-time payments.</p>"
        "</main></body></html>")
    out = gather("What is the fraud detection market size?", urls=["https://n.example.com/a"])
    assert out["sources"][0]["published"] == "2026-02-10"


def test_page_from_response_handles_non_html():
    from atlas_gtm.extract import page_from_response
    from atlas_gtm.http import Response

    def resp(text, ctype):
        return Response(url="https://x.example.com/f", status=200, ok=True, text=text, content_type=ctype)

    page, why = page_from_response(resp("line one\nline two", "application/pdf"))
    assert why is None and page.markdown == "line one\n\nline two" and page.word_count == 4
    page, _ = page_from_response(resp("# Notes\nplain words", "text/markdown; charset=utf-8"))
    assert page.text == "# Notes\nplain words"
    page, _ = page_from_response(resp("<html><body><p>Hello there</p></body></html>", ""))
    assert page.text == "Hello there"
    assert page_from_response(resp("PK\ufffd\ufffd\ufffd\ufffd", "application/zip")) == (None, "not a readable page (content-type application/zip)")
    assert page_from_response(resp("  ", "text/plain"))[0] is None


def test_inline_markup_does_not_put_spaces_into_sentences():
    from atlas_gtm.extract import parse_html

    html = ('<html><body><main><h2>Why <em>HTTPX</em>?</h2>'
            '<p>It includes a <a href="/cli">command line client</a>, supports <b>HTTP/1.1</b> and <b>HTTP/2</b>, and '
            'grew 38<sup>%</sup> (see <a href="/r">the report</a>).</p>'
            '<p>First line<br>second line</p><div>Left</div><div>Right</div>'
            '<pre><code><span>r</span> = <span>httpx</span>.<button class="hover">get</button>(<span>url</span>)</code></pre>'
            '</main></body></html>')
    page = parse_html(html, "https://example.com/")
    assert page.headings == [("h2", "Why HTTPX?")]
    assert "It includes a command line client, supports HTTP/1.1 and HTTP/2, and grew 38% (see the report)." in page.text
    assert "First line second line" in page.text  # a line break still separates words
    assert "r = httpx.get(url)" in page.text
    assert "LeftRight" not in page.text


def test_text_in_plain_divs_is_kept_and_adjacent_items_stay_apart():
    from atlas_gtm.extract import parse_html

    html = ('<html><body><main><div class="hero"><span>Stop fraud before it happens.</span><span>Trusted by 400 lenders.</span>'
            '<div>Realtime scoring for <a href="/upi">UPI</a> and cards</div></div>'
            '<div><a href="/get">Get Sentinel®</a><a href="/docs">Read the docs</a></div>'
            '<div><span>$</span><span>49</span><span>/mo</span> <span>Node.js</span><sup>®</sup></div>'
            '<div hidden>mobile menu copy</div><div style="display:none">cookie text</div>'
            '<p>Only paragraph.</p></main></body></html>')
    lines = parse_html(html, "https://example.com/").text.splitlines()
    assert lines == ["Stop fraud before it happens. Trusted by 400 lenders.", "Realtime scoring for UPI and cards",
                     "Get Sentinel® Read the docs", "$49/mo Node.js®", "Only paragraph."]


def test_socials_prefer_the_profile_over_share_and_deep_links():
    from atlas_gtm.extract import parse_html

    html = ('<html><body><a href="https://github.com/acme/site/issues/new?template=bug.yaml">Report a bug</a>'
            '<a href="https://twitter.com/intent/tweet?text=hi">Share</a><a href="https://youtube.com/watch?v=abc">Demo</a>'
            '<a href="https://github.com/acme">GitHub</a><a href="https://twitter.com/acmehq">Twitter</a>'
            '<a href="https://www.linkedin.com/company/acme/">LinkedIn</a></body></html>')
    socials = parse_html(html, "https://acme.com/").socials
    assert socials["github"] == "https://github.com/acme" and socials["twitter"] == "https://twitter.com/acmehq"
    assert socials["linkedin"].endswith("/company/acme/") and "youtube" not in socials  # a video is not a channel
