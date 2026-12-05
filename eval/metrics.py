"""Evaluation metrics (pure Python, no dependencies).

CER = character edit distance / reference length
WER = word edit distance / reference word count
Both after whitespace normalisation (runs of whitespace -> one space, trimmed);
case and punctuation are kept, so a casing fix counts as a correction.
Recall@k = share of queries whose relevant document appears in the top-k results.
Ranking uses Okapi BM25 over the same tokenisation for raw, AI and ground-truth corpora,
so the comparison isolates text quality (it is not PostgreSQL ts_rank; see README).
"""
from __future__ import annotations

import math
import re
from collections import Counter


def normalise(text: str) -> str:
    return " ".join((text or "").split())


def edit_distance(a, b) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(hyp: str, ref: str) -> float:
    r, h = normalise(ref), normalise(hyp)
    return edit_distance(h, r) / max(1, len(r))


def wer(hyp: str, ref: str) -> float:
    r, h = normalise(ref).split(), normalise(hyp).split()
    return edit_distance(h, r) / max(1, len(r))


_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "is", "at", "by", "be"}


def tokens(text: str) -> list[str]:
    out = []
    for t in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if t in _STOP:
            continue
        # light stemming so "pumps" ~ "pump" (mirrors what FTS stemmers do)
        for suf in ("ing", "es", "s"):
            if len(t) > 4 and t.endswith(suf):
                t = t[: -len(suf)]
                break
        out.append(t)
    return out


class BM25:
    def __init__(self, docs: dict[str, str], k1: float = 1.5, b: float = 0.75):
        self.ids = list(docs)
        self.toks = {i: tokens(docs[i]) for i in self.ids}
        self.tf = {i: Counter(t) for i, t in self.toks.items()}
        n = len(self.ids)
        self.avgdl = sum(len(t) for t in self.toks.values()) / max(1, n)
        df = Counter(w for t in self.toks.values() for w in set(t))
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}
        self.k1, self.b = k1, b

    def search(self, query: str, k: int = 5) -> list[str]:
        q = tokens(query)
        scores = {}
        for i in self.ids:
            dl = len(self.toks[i]) or 1
            s = 0.0
            for w in q:
                f = self.tf[i].get(w, 0)
                if f:
                    s += self.idf.get(w, 0) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            if s > 0:
                scores[i] = s
        return sorted(scores, key=lambda i: (-scores[i], i))[:k]


def recall_at_k(index: BM25, queries: list[dict], k: int = 5) -> float:
    if not queries:
        return float("nan")
    hits = 0
    for q in queries:
        top = index.search(q["q"], k)
        hits += any(r in top for r in q["relevant"])
    return hits / len(queries)
