"""Claude-powered deep research (optional; spends tokens).

plan -> parallel web investigation (Claude web search with native citations) -> claim-level
verification against the verbatim cited text -> gap analysis / follow-up round -> synthesis
that may only cite verified evidence -> the same zero-token citation audit + bibliography as
`research_build_report`.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from pydantic import BaseModel

from ..citations import Evidence, SourceRegistry, extract_findings
from ..research import Ledger, build_report
from .client import LLM

DEPTHS = {"quick": (3, 1), "standard": (5, 2), "deep": (8, 3)}  # (sub-questions, rounds)


class SubQuestion(BaseModel):
    id: str
    question: str
    why: str


class Plan(BaseModel):
    objective: str
    sub_questions: list[SubQuestion]
    outline: list[str]


class Verdict(BaseModel):
    evidence_id: str
    verdict: Literal["supported", "partial", "unsupported"]
    note: str


class Verification(BaseModel):
    verdicts: list[Verdict]


class GapReview(BaseModel):
    done: bool
    contradictions: list[str]
    follow_up_questions: list[SubQuestion]


PLANNER = """You plan rigorous research. Break the user's question into focused, independently
searchable sub-questions that together fully answer it, covering definitions, quantitative facts,
recent developments, competing viewpoints and primary sources where they matter."""

INVESTIGATOR = """You are a meticulous research analyst. Use web search and fetch to answer the
sub-question from primary and authoritative sources (official filings, regulators, peer-reviewed
work, company sources, tier-1 press) and prefer recent material. State specific facts, figures and
dates, each grounded in what a source actually says. Note disagreements between sources and say so
plainly when evidence is thin. Be concise: findings, not commentary."""

VERIFIER = """You verify claims against the exact source text they cite. For each claim, decide
whether the quoted text supports it: 'supported' (fully), 'partial' (overstated, missing context,
different date or number), or 'unsupported'. Judge only against the quotes given."""

REVIEWER = """You review research progress against a plan. Identify what is still unanswered or
weakly supported and any contradictions between sources, and propose at most 3 targeted follow-up
sub-questions. Set done=true when the evidence already answers the question well."""

WRITER = """You write decision-grade research reports in the style of a top-tier analyst or law
firm memo: direct answer first, then the evidence. Every factual sentence must cite sources with
[n] using only the numbered sources provided, and must be supported by the listed evidence. If
evidence conflicts, say so and explain which source is more credible. Include a short
'Confidence and gaps' section. Use markdown headings; no bibliography (it is appended for you)."""


class DeepResearcher:
    def __init__(self, llm: LLM | None = None, depth: str = "standard") -> None:
        self.llm = llm or LLM()
        self.n_questions, self.rounds = DEPTHS.get(depth, DEPTHS["standard"])

    # ------------------------------------------------------------------ steps
    def plan(self, question: str) -> Plan:
        self.llm.event("planning")
        return self.llm.structured(
            f"Question: {question}\n\nPlan at most {self.n_questions} sub-questions with ids q1, q2, ...",
            Plan, system=PLANNER, effort="high", model=self.llm.settings.model,
        )

    def investigate(self, sq: SubQuestion, registry: SourceRegistry, allowed_domains=None, blocked_domains=None):
        self.llm.event(f"investigating {sq.id}: {sq.question}")
        blocks = self.llm.web_research(
            f"Sub-question: {sq.question}\n(Why it matters: {sq.why})",
            system=INVESTIGATOR, effort="medium",
            allowed_domains=allowed_domains, blocked_domains=blocked_domains,
        )
        return extract_findings(blocks, registry, sq.id)

    def verify(self, evidence: list[Evidence], registry: SourceRegistry) -> None:
        if not evidence:
            return
        lines = []
        for e in evidence:
            quotes = " | ".join(f'[{q.source_id}] "{q.text}"' for q in e.quotes)
            lines.append(f"{e.id}: CLAIM: {e.claim}\n    QUOTES: {quotes}")
        result = self.llm.structured("\n".join(lines), Verification, system=VERIFIER, effort="low")
        by_id = {v.evidence_id: v for v in result.verdicts}
        for e in evidence:
            v = by_id.get(e.id)
            if v:
                e.verdict, e.note = v.verdict, v.note

    def review(self, question: str, plan: Plan, evidence: list[Evidence]) -> GapReview:
        summary = "\n".join(f"- ({e.question_id}, {e.verdict}) {e.claim}" for e in evidence if e.verdict != "unsupported")
        return self.llm.structured(
            f"Question: {question}\nPlan: {[q.question for q in plan.sub_questions]}\n\nVerified findings:\n{summary}",
            GapReview, system=REVIEWER, effort="medium",
        )

    # ------------------------------------------------------------------ run
    def run(self, question: str, *, allowed_domains: list[str] | None = None,
            blocked_domains: list[str] | None = None, title: str | None = None) -> dict:
        started = time.time()
        plan = self.plan(question)
        registry = SourceRegistry()
        evidence: list[Evidence] = []
        pending = plan.sub_questions[: self.n_questions]
        contradictions: list[str] = []

        for round_no in range(self.rounds):
            with ThreadPoolExecutor(max_workers=self.llm.settings.max_parallel) as pool:
                results = list(pool.map(lambda q: self.investigate(q, registry, allowed_domains, blocked_domains), pending))
            new = [e for r in results for e in r.evidence]
            # Unique ids across rounds.
            for e in new:
                e.id = f"r{round_no + 1}-{e.id}"
            self.llm.event(f"verifying {len(new)} claims")
            for i in range(0, len(new), 25):
                self.verify(new[i:i + 25], registry)
            evidence.extend(new)
            if round_no == self.rounds - 1:
                break
            gap = self.review(question, plan, evidence)
            contradictions.extend(gap.contradictions)
            if gap.done or not gap.follow_up_questions:
                break
            pending = gap.follow_up_questions[:3]
            self.llm.event(f"follow-up round: {[q.question for q in pending]}")

        usable = [e for e in evidence if e.verdict in ("supported", "partial")]
        # Persist as a ledger so the zero-token audit/report tools work on it too.
        ledger = Ledger.new(question)
        ledger.registry = registry
        for e in usable:
            for q in e.quotes:
                ledger.evidence.append({"id": f"E{len(ledger.evidence) + 1}", "source_id": q.source_id,
                                        "quote": q.text, "kind": "claude-citation", "claim": e.claim,
                                        "verdict": e.verdict})
        ledger.save()

        sources_txt = "\n".join(f"[{s.id}] {s.title} - {s.url} (credibility: {s.tier})" for s in registry.all())
        ev_txt = "\n".join(
            f"- {e.claim} {{sources: {e.source_ids}; {e.verdict}{'; ' + e.note if e.note and e.verdict == 'partial' else ''}}}"
            for e in usable
        )
        self.llm.event("writing report")
        body = self.llm.text(
            f"Question: {question}\n\nSuggested outline: {plan.outline}\n\nSources:\n{sources_txt}\n\n"
            f"Verified evidence:\n{ev_txt}\n\nKnown contradictions: {contradictions or 'none noted'}",
            system=WRITER, effort="high", model=self.llm.settings.model,
        )
        report = build_report(title or question, body, ledger.id)
        return {
            "question": question,
            "ledger_id": ledger.id,
            "report_path": report.get("path"),
            "audit": report["audit"],
            "sources": len(registry),
            "claims": {"total": len(evidence), "supported": sum(e.verdict == "supported" for e in evidence),
                       "partial": sum(e.verdict == "partial" for e in evidence),
                       "unsupported": sum(e.verdict == "unsupported" for e in evidence)},
            "usage": self.llm.usage.summary(),
            "elapsed_s": round(time.time() - started, 1),
        }
