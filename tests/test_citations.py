from atlas_gtm.citations import SourceRegistry, extract_findings, validate_report_citations


def test_extract_findings_from_claude_blocks():
    blocks = [
        {"type": "web_search_tool_result", "content": [
            {"type": "web_search_result", "url": "https://www.reuters.com/a", "title": "Reuters A", "page_age": "2026-11-01"},
            {"type": "web_search_result", "url": "https://blog.example.com/b", "title": "Blog B"},
        ]},
        {"type": "text", "text": "Here is what I found.", "citations": None},
        {"type": "text", "text": "Acme raised $40M in November 2026.", "citations": [
            {"type": "web_search_result_location", "url": "https://reuters.com/a/", "title": "Reuters A",
             "cited_text": "Acme said on Monday it raised $40 million"}]},
    ]
    reg = SourceRegistry()
    f = extract_findings(blocks, reg, "q1")
    assert len(reg) == 2  # reuters.com/a and www.reuters.com/a/ are the same source
    assert len(f.evidence) == 1 and f.evidence[0].source_ids == [1]
    assert reg.get(1).tier == "tier1-news"
    assert "Here is what I found." in f.uncited_text


def test_validate_report_citations():
    clean, cited, invalid = validate_report_citations("A [1]. B [2, 7]. C [9].", {1, 2})
    assert clean == "A [1]. B [2]. C ." and cited == {1, 2} and invalid == {7, 9}
