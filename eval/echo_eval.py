"""Evaluate Echo's question answering against a running server (real API, real engine).

    python eval/echo_eval.py --engine haystack            # or gemini
        [--base http://localhost:8000] [--questions eval/echo_questions.json] [--out eval/results]
    Credentials: ECHO_EMAIL / ECHO_PASSWORD environment variables (the account that holds the sample data).

Metrics per question (and averaged per engine):
  keyword_recall   fraction of required facts (keywords) present in the answer
  source_hit       at least one expected source was cited
  cite_precision   share of cited sources that are expected sources (citations to unrelated sources lower it)
  citation_cover   share of answer sentences that carry a citation (proxy for groundedness)
  invalid_refs     citations the model invented, removed by the server (any > 0 = attempted fabrication)
  refusal_ok       unanswerable questions: answer says the memory has no such information (and cites nothing)
  latency_s, tokens (from /api/usage deltas), status
A question "passes" when keyword_recall == 1 and source_hit (answerable) or refusal_ok (unanswerable).
Nothing is estimated: failed or timed-out answers are reported as failures.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

REFUSAL = re.compile(r"(no (information|record|data|mention)|not (found|mentioned|contain|available|in the)|"
                     r"does(n't| not) (contain|include|mention|have)|could(n't| not) find|unable to find|"
                     r"there is no|isn't (any|in)|is not (in|recorded)|don't have|do not have|cannot find|can't find)",
                     re.I)


class Api:
    def __init__(self, base):
        self.base, self.token = base.rstrip("/") + "/api", None

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"null")


def kw_hit(answer: str, kw: str) -> bool:
    a = answer.lower()
    return any(alt.strip().lower() in a for alt in kw.split("|"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["haystack", "gemini"], required=True)
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--questions", default=str(Path(__file__).parent / "echo_questions.json"))
    ap.add_argument("--out", default=str(Path(__file__).parent / "results"))
    ap.add_argument("--timeout", type=int, default=900, help="seconds to wait per answer")
    ap.add_argument("--only", help="comma-separated question ids")
    args = ap.parse_args()

    email, pw = os.environ.get("ECHO_EMAIL"), os.environ.get("ECHO_PASSWORD")
    if not email or not pw:
        sys.exit("set ECHO_EMAIL and ECHO_PASSWORD")
    api = Api(args.base)
    api.token = api.call("POST", "/auth/login", {"email": email, "password": pw})["access_token"]
    qs = json.loads(Path(args.questions).read_text(encoding="utf-8"))["questions"]
    if args.only:
        keep = set(args.only.split(","))
        qs = [q for q in qs if q["id"] in keep or q.get("follow_up_of") in keep]

    file_cache: dict[str, str] = {}

    def filenames(doc_id):
        if doc_id not in file_cache:
            d = api.call("GET", f"/documents/{doc_id}")
            names = d["filename"]
            if d.get("parent_id"):
                names += " " + api.call("GET", f"/documents/{d['parent_id']}")["filename"]
            file_cache[doc_id] = names.lower()
        return file_cache[doc_id]

    convs, rows = {}, []
    for q in qs:
        conv = convs.get(q.get("follow_up_of"))
        used0 = api.call("GET", "/usage")["total_tokens"]
        t0 = time.time()
        r = api.call("POST", "/ask", {"question": q["question"], "conversation_id": conv, "engine": args.engine})
        convs[q["id"]] = cid = r["conversation_id"]
        msg_id, m = r["message"]["id"], None
        while time.time() - t0 < args.timeout:
            m = next(x for x in api.call("GET", f"/conversations/{cid}")["messages"] if x["id"] == msg_id)
            if m["status"] != "processing":
                break
            time.sleep(3)
        latency = time.time() - t0
        tokens = api.call("GET", "/usage")["total_tokens"] - used0
        status = m["status"] if m and m["status"] != "processing" else "timeout"
        answer = (m or {}).get("content") or ""
        cites = (m or {}).get("citations") or []
        invalid = sum(len(t.get("removed", [])) for t in (m or {}).get("tool_calls", []) if t.get("tool") == "citation_check")
        cited_files = [filenames(c["document_id"]) for c in cites]
        sents = [x for x in re.split(r"(?<=[.!?])\s+|\n+", answer) if len(x.strip()) > 20]
        cover = (sum(1 for x in sents if re.search(r"\[P\d+", x)) / len(sents)) if sents else 0.0
        row = {"id": q["id"], "type": q["type"], "question": q["question"], "status": status,
               "latency_s": round(latency, 1), "tokens": tokens, "answer": answer, "error": (m or {}).get("error"),
               "cited": sorted(set(cited_files)), "invalid_refs": invalid, "citation_cover": round(cover, 2),
               "tools": [t.get("tool") for t in (m or {}).get("tool_calls", []) if t.get("tool") != "citation_check"]}
        if q.get("unanswerable"):
            row["refusal_ok"] = status == "done" and bool(REFUSAL.search(answer))
            row["passed"] = row["refusal_ok"]
        else:
            hits = [kw for kw in q["keywords"] if kw_hit(answer, kw)]
            row["keyword_recall"] = round(len(hits) / len(q["keywords"]), 2)
            row["missing"] = [kw for kw in q["keywords"] if kw not in hits]
            exp = [s.lower() for s in q["sources"]]
            good = [f for f in cited_files if any(e in f for e in exp)]
            row["source_hit"] = bool(good)
            row["cite_precision"] = round(len(good) / len(cited_files), 2) if cited_files else 0.0
            row["passed"] = status == "done" and row["keyword_recall"] == 1 and row["source_hit"]
        rows.append(row)
        print(f"{q['id']:3} {'PASS' if row['passed'] else 'fail'} {status:8} {latency:6.1f}s "
              f"kw={row.get('keyword_recall', '-')} src={row.get('source_hit', '-')} refusal={row.get('refusal_ok', '-')}",
              flush=True)

    ans = [r for r in rows if "keyword_recall" in r]
    una = [r for r in rows if "refusal_ok" in r]
    avg = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
    summary = {
        "engine": args.engine, "health": api.call("GET", "/system"), "run_at": datetime.now().isoformat(timespec="seconds"),
        "questions": len(rows), "passed": sum(r["passed"] for r in rows),
        "failed_or_timeout": sum(r["status"] != "done" for r in rows),
        "keyword_recall": avg([r["keyword_recall"] for r in ans]),
        "source_hit_rate": avg([float(r["source_hit"]) for r in ans]),
        "cite_precision": avg([r["cite_precision"] for r in ans]),
        "citation_cover": avg([r["citation_cover"] for r in rows if r["status"] == "done"]),
        "invalid_refs_total": sum(r["invalid_refs"] for r in rows),
        "refusal_accuracy": avg([float(r["refusal_ok"]) for r in una]),
        "median_latency_s": sorted(r["latency_s"] for r in rows)[len(rows) // 2] if rows else None,
        "tokens_total": sum(r["tokens"] for r in rows),
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"echo_{args.engine}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1,
                                                             default=str), encoding="utf-8")
    h = summary["health"]
    model = h.get("ollama_chat_model") if args.engine == "haystack" else h.get("agent_model")
    lines = [f"# Echo Q&A evaluation - {args.engine} ({model})", "", f"Run {summary['run_at']} on the Northwind sample.", "",
             "| Metric | Value |", "|---|---|"]
    for k in ("questions", "passed", "failed_or_timeout", "keyword_recall", "source_hit_rate", "cite_precision",
              "citation_cover", "invalid_refs_total", "refusal_accuracy", "median_latency_s", "tokens_total"):
        lines.append(f"| {k} | {summary[k]} |")
    lines += ["", "| id | type | pass | kw recall | source hit | refusal | latency s | missing / error |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['id']} | {r['type']} | {'✅' if r['passed'] else '❌'} | {r.get('keyword_recall', '')} | "
                     f"{r.get('source_hit', '')} | {r.get('refusal_ok', '')} | {r['latency_s']} | "
                     f"{', '.join(r.get('missing', [])) or (r['error'] or '')} |")
    (out / f"echo_{args.engine}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(summary | {"health": None}, indent=1))


if __name__ == "__main__":
    main()
