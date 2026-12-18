"""The optional Claude layer, exercised end-to-end against a scripted fake client (no API calls)."""

import re
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("anthropic")

from atlas_gtm.ai.autopilot import run as autopilot_run  # noqa: E402
from atlas_gtm.ai.client import LLM  # noqa: E402
from atlas_gtm.ai.deep_research import (  # noqa: E402
    DeepResearcher,
    GapReview,
    Plan,
    SubQuestion,
    Verdict,
    Verification,
)
from atlas_gtm.config import get_settings  # noqa: E402

USAGE = NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0, cache_creation_input_tokens=0,
           server_tool_use=NS(web_search_requests=2, web_fetch_requests=0))


def msg(content, stop="end_turn"):
    return NS(content=content, stop_reason=stop, usage=USAGE, model="claude-opus-5-5", container=None, stop_details=None)


def text(t, citations=None):
    return NS(type="text", text=t, citations=citations)


class _Stream:
    def __init__(self, m):
        self.m = m

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.m


class FakeClient:
    def __init__(self, stream_script, parse_fn=None):
        self.stream_script = list(stream_script)
        self.parse_fn = parse_fn
        self.stream_calls, self.parse_calls = [], []
        self.beta = NS(messages=NS(stream=self._stream, parse=self._parse))

    def _stream(self, **kw):
        kw = {**kw, "messages": list(kw["messages"])}  # snapshot: the caller keeps appending
        self.stream_calls.append(kw)
        item = self.stream_script.pop(0)
        return _Stream(item(kw) if callable(item) else item)

    def _parse(self, **kw):
        self.parse_calls.append(kw)
        out = self.parse_fn(kw)
        return NS(parsed_output=out, stop_reason="end_turn", usage=USAGE, model="claude-opus-5-5", stop_details=None)


def research_msg(kw):
    q = kw["messages"][0]["content"]
    n = re.search(r"q\d", q)
    tag = n.group(0) if n else "q"
    return msg([
        NS(type="server_tool_use", id="s1", name="web_search", input={"query": q}),
        NS(type="web_search_tool_result", tool_use_id="s1", content=[
            NS(type="web_search_result", url=f"https://www.reuters.com/{tag}", title=f"Reuters {tag}", page_age="2026-11-01"),
        ]),
        text(f"Finding for {tag}: the market reached $52.8 billion in 2025.", [
            NS(type="web_search_result_location", url=f"https://www.reuters.com/{tag}", title=f"Reuters {tag}",
               cited_text="the fraud detection market reached $52.8 billion in 2025")]),
    ])


def parse_fn(kw):
    schema = kw["output_format"]
    if schema is Plan:
        return Plan(objective="size the market", outline=["Answer", "Evidence"], sub_questions=[
            SubQuestion(id="q1", question="market size q1", why="core"),
            SubQuestion(id="q2", question="growth q2", why="trend")])
    if schema is Verification:
        ids = re.findall(r"^(r\d-q\d-e\d+): CLAIM", kw["messages"][0]["content"], re.M)
        return Verification(verdicts=[Verdict(evidence_id=i, verdict="supported", note="") for i in ids])
    if schema is GapReview:
        return GapReview(done=True, contradictions=[], follow_up_questions=[])
    raise AssertionError(schema)


def test_deep_research_pipeline():
    writer = msg([text("## Answer\nThe market reached $52.8 billion in 2025 [1]. Bogus [42].")])
    fake = FakeClient([research_msg, research_msg, writer], parse_fn)
    llm = LLM(settings=get_settings(), client=fake)
    out = DeepResearcher(llm, depth="quick").run("How big is the fraud detection market?")
    assert out["claims"] == {"total": 2, "supported": 2, "partial": 0, "unsupported": 0}
    assert out["sources"] == 2
    report = open(out["report_path"]).read()
    assert "[42]" not in report and "## Sources" in report and "reuters.com" in report
    assert out["usage"]["total_cost_usd"] > 0
    # requests use adaptive thinking, effort, and server-side fallbacks
    first = fake.parse_calls[0]
    assert first["thinking"] == {"type": "adaptive"} and first["fallbacks"] == "default"
    assert "temperature" not in first
    web = fake.stream_calls[0]["tools"]
    assert web[0]["type"] == "web_search_20260318" and web[1]["type"] == "web_fetch_20260318"


def test_autopilot_runs_registry_tools():
    turn1 = msg([
        text("Checking the draft."),
        NS(type="tool_use", id="t1", name="lint_email", input={"subject": "Hi", "body": "Worth a chat?"}),
        NS(type="tool_use", id="t2", name="source_credibility", input={"urls": ["https://sec.gov/x"]}),
    ], stop="tool_use")
    turn2 = msg([text("Done: the email needs more detail.")])
    fake = FakeClient([turn1, turn2])
    out = autopilot_run("Lint my email", llm=LLM(settings=get_settings(), client=fake))
    assert out["result"] == "Done: the email needs more detail."
    assert [c["tool"] for c in out["tool_calls"]] == ["lint_email", "source_credibility"]
    second = fake.stream_calls[1]["messages"]
    results = second[-1]["content"]
    assert second[-1]["role"] == "user" and {r["tool_use_id"] for r in results} == {"t1", "t2"}
    names = {t["name"] for t in fake.stream_calls[0]["tools"]}
    assert "crm_push_hubspot" not in names and "multi_source_search" in names and "web_search" in names


def test_refusal_is_surfaced():
    from atlas_gtm.ai.client import RefusalError

    refused = NS(content=[], stop_reason="refusal", usage=USAGE, model="claude-opus-5-5", container=None,
                 stop_details=NS(category="cyber", explanation="declined"))
    llm = LLM(settings=get_settings(), client=FakeClient([refused]))
    with pytest.raises(RefusalError):
        llm.text("hi", system="s")
