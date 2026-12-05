"""Explicit test doubles for Gemini (never used outside tests)."""
from __future__ import annotations

import hashlib
import re
from types import SimpleNamespace

import numpy as np
from google.genai import types

from app.ai import KEntity, KItem, KnowledgeOut, LinkJudgement, LinksOut, TranscriptOut, TranscriptSegment, Usage
from app.llm import AIError


def bow_vector(text: str, dims: int = 256) -> np.ndarray:
    """Deterministic bag-of-words embedding: texts sharing words are similar."""
    v = np.zeros(dims, dtype=np.float32)
    for w in re.findall(r"[a-z]{4,}", text.lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % dims] += 1
    n = np.linalg.norm(v)
    return v / n if n else v


class FakeAI:
    """Knowledge: every line 'KIND: title' in a passage becomes an item (entities in {braces}).
    Links: every candidate pair is judged 'solves' and noteworthy. Agent: replays a script."""
    model_name = "fake-ai"
    embed_model = "fake-embed"
    engine = "fake"
    types = types

    def __init__(self, script=None, fail: AIError | None = None):
        self.script = list(script or [])
        self.fail = fail
        self.calls: dict[str, int] = {}
        self.agent_contents = []

    def _count(self, k):
        self.calls[k] = self.calls.get(k, 0) + 1
        if self.fail:
            raise self.fail

    def _u(self, tokens=50):
        return Usage(self.model_name, prompt_tokens=tokens - 10, output_tokens=10, total_tokens=tokens, latency_ms=1)

    def transcribe(self, data, mime, context):
        self._count("transcribe")
        segs = [TranscriptSegment(start_s=i * 100.0, end_s=i * 100.0 + 90, speaker="Arjun",
                                  text=f"Segment {i}: we decided to switch supplier.") for i in range(3)]
        return TranscriptOut(title="Supplier review", summary="Switch supplier.", language="en", duration_s=300.0,
                             segments=segs), self._u()

    def extract_knowledge(self, passages, context):
        self._count("knowledge")
        items = []
        for m in re.finditer(r"\[P(\d+)\][^\n]*\n(.*?)(?=\n\[P\d+\]|\Z)", passages, re.S):
            for line in m.group(2).splitlines():
                mm = re.match(r"\s*(DECISION|ISSUE|SOLUTION|ACTION): (.+)", line)
                if mm:
                    ents = [KEntity(name=e, type="project", role="") for e in re.findall(r"\{(.+?)\}", mm.group(2))]
                    items.append(KItem(kind={"ACTION": "action_item"}.get(mm.group(1), mm.group(1).lower()),
                                       title=re.sub(r"[{}]", "", mm.group(2)), detail="", rationale="",
                                       evidence=mm.group(2)[:80], occurred_on="", status="", owner_name="",
                                       due_on="", passage=int(m.group(1)), entities=ents))
        return KnowledgeOut(summary="summary", items=items), self._u(100)

    def embed(self, texts, task):
        self._count("embed")
        return [bow_vector(t) for t in texts], Usage("fake-embed", latency_ms=1)

    same_subject = True

    def judge_links(self, pairs_text):
        self._count("judge")
        n = len(re.findall(r"^Pair \d+", pairs_text, re.M))
        return LinksOut(judgements=[LinkJudgement(pair=i + 1, same_subject=self.same_subject, relation="solves", noteworthy=True,
                                                  headline="Solved before", explanation="Same Wi-Fi roaming issue.")
                                    for i in range(n)]), self._u(30)

    def generate(self, contents, system, tools):
        self._count("generate")
        self.agent_contents.append((system, list(contents)))
        step = self.script.pop(0)
        if callable(step):
            step = step(contents)
        if isinstance(step, str):
            parts = [types.Part.from_text(text=step)]
        else:  # (tool name, args)
            parts = [types.Part(function_call=types.FunctionCall(name=step[0], args=step[1]))]
        resp = SimpleNamespace(candidates=[SimpleNamespace(content=types.Content(role="model", parts=parts))])
        return resp, self._u(200)
