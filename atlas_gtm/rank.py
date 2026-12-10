"""Lexical ranking utilities (BM25, sentence splitting, overlap) - no ML deps, no tokens."""

from __future__ import annotations

import math
import re
from collections import Counter

STOPWORDS = set(
    """a about above after again against all am an and any are as at be because been before being below between
    both but by can could did do does doing down during each few for from further had has have having he her here
    hers herself him himself his how i if in into is it its itself just me more most my myself no nor not now of off
    on once only or other our ours ourselves out over own same she should so some such than that the their theirs
    them themselves then there these they this those through to too under until up very was we were what when where
    which while who whom why will with would you your yours yourself yourselves also may might must shall via per
    within without across among upon onto however therefore thus etc vs using use used new one two""".split()
)

_WORD = re.compile(r"[a-z0-9][a-z0-9\-\.%$]*[a-z0-9%]|[a-z0-9]")
_SENT_SPLIT = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[A-Z0-9\"'(\[])")
_NUMBER = re.compile(r"(?<![\w.])[$€£₹]?\d[\d,]*(?:\.\d+)?\s?(?:%|percent|[kmb]n?\b|million|billion|trillion|x\b)?", re.I)


def stem(word: str) -> str:
    for suffix in ("ations", "ation", "ingly", "ings", "ing", "edly", "ies", "ied", "es", "ed", "ly", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)] + ("y" if suffix in ("ies", "ied") else "")
    return word


def tokenize(text: str, keep_stopwords: bool = False) -> list[str]:
    words = _WORD.findall((text or "").lower())
    return [stem(w) for w in words if keep_stopwords or (w not in STOPWORDS and len(w) > 1)]


def split_sentences(text: str, min_len: int = 40, max_len: int = 700) -> list[str]:
    out: list[str] = []
    for block in (text or "").split("\n"):
        block = block.strip()
        if not block:
            continue
        for sent in _SENT_SPLIT.split(block):
            sent = sent.strip()
            if min_len <= len(sent) <= max_len:
                out.append(sent)
            elif len(sent) > max_len:  # very long block: hard-wrap on ; or ,
                for piece in re.split(r"(?<=[;:])\s+", sent):
                    if min_len <= len(piece) <= max_len:
                        out.append(piece)
    return out


def numbers_in(text: str) -> set[str]:
    return {re.sub(r"[\s,]", "", m.group(0)).lower() for m in _NUMBER.finditer(text or "") if any(c.isdigit() for c in m.group(0))}


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.4, b: float = 0.75) -> None:
        self.docs = docs
        self.k1, self.b = k1, b
        self.avgdl = (sum(len(d) for d in docs) / len(docs)) if docs else 0.0
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(d) for d in docs]

    def score(self, query: list[str], i: int) -> float:
        tf, dl = self.tf[i], len(self.docs[i])
        s = 0.0
        for t in set(query):
            if t not in tf:
                continue
            f = tf[t]
            s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1)))
        return s

    def top(self, query: list[str], k: int) -> list[tuple[float, int]]:
        scored = [(self.score(query, i), i) for i in range(len(self.docs))]
        scored = [x for x in scored if x[0] > 0]
        scored.sort(reverse=True)
        return scored[:k]


def jaccard(a: list[str] | set[str], b: list[str] | set[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def coverage(claim_tokens: list[str], quote_tokens: list[str]) -> float:
    """Share of the claim's content words that appear in the quote."""
    sc = set(claim_tokens)
    if not sc:
        return 0.0
    return len(sc & set(quote_tokens)) / len(sc)


def top_terms(text: str, k: int = 25) -> list[tuple[str, int]]:
    words = [w for w in re.findall(r"[a-z][a-z\-]{2,}", (text or "").lower()) if w not in STOPWORDS]
    return Counter(words).most_common(k)


def top_bigrams(text: str, k: int = 15) -> list[tuple[str, int]]:
    words = [w for w in re.findall(r"[a-z][a-z\-]{2,}", (text or "").lower())]
    grams = [f"{a} {b}" for a, b in zip(words, words[1:]) if a not in STOPWORDS and b not in STOPWORDS]
    return Counter(grams).most_common(k)


_BOILERPLATE = re.compile(
    r"cookie|javascript|all rights reserved|subscribe|newsletter|sign up|log ?in|privacy policy|terms of (use|service)|"
    r"click here|pages displaying|this article (appears|needs|may)|citation needed|retrieved \d|archived from|"
    r"skip to (main )?content|share this|follow us|download (the|our) (app|report)|book a demo|accept all|"
    r"^\s*[\u2191^]|\s\.\s+[\w.-]+\.(com|org|net|io|co)\s*\.?\s*$",  # citation backlinks / "... site.com ." refs
    re.I,
)
_QUANT_Q = re.compile(r"\b(how (much|many|large|big|fast|often|long)|what (percent|percentage|share|size|number)|"
                      r"market size|growth rate|cagr|revenue|valuation|statistics?|figures?)\b", re.I)


def bigrams(tokens: list[str]) -> set[tuple[str, str]]:
    return set(zip(tokens, tokens[1:]))


def rank_passages(question: str, passages: list[str], k: int, extra_terms: list[str] | None = None) -> list[tuple[float, int]]:
    """Rank passages for a question: BM25, re-weighted by query-term coverage, phrase (bigram) matches,
    numbers for quantitative questions, and a boilerplate penalty. Returns [(score, index)]."""
    query = tokenize(question + " " + " ".join(extra_terms or []))
    if not query or not passages:
        return []
    qset, qbi = set(query), bigrams(tokenize(question))
    quantitative = bool(_QUANT_Q.search(question))
    docs = [tokenize(p) for p in passages]
    bm25 = BM25(docs)
    need = 1 if len(qset) <= 2 else 2
    out: list[tuple[float, int]] = []
    for i, toks in enumerate(docs):
        if len(passages[i].split()) < 8 or _BOILERPLATE.search(passages[i]):
            continue
        matched = qset & set(toks)
        if len(matched) < need:
            continue
        base = bm25.score(query, i)
        if base <= 0:
            continue
        bonus = 1.0 + 0.6 * len(qbi & bigrams(toks))
        if quantitative and numbers_in(passages[i]):
            bonus += 0.5
        out.append((base * bonus * math.sqrt(len(matched) / len(qset)), i))
    out.sort(reverse=True)
    return out[:k]
