"""Compare raw extraction vs. Gemini-corrected text on the labelled eval set.

For every sample it runs the SAME code paths the app uses:
  app.extraction.extract_pages   (Tesseract OCR / embedded PDF text)
  app.llm.get_suggester().suggest (Gemini, if configured)
and records CER, WER, processing time, tokens and cost. Recall@5 is computed for
raw, AI-corrected and ground-truth text (ground truth = upper bound).

No fabrication policy
* Tesseract missing -> the script stops (raw OCR numbers would be meaningless) unless
  --allow-missing-ocr, in which case raw metrics are reported as "not run".
* Gemini not configured -> AI columns are "not run". DEMO_MODE is refused for eval.
* Cost is only reported when GEMINI_*_USD_PER_MTOK prices are configured.

Usage:
  python run_eval.py [--out results] [--limit N] [--allow-missing-ocr] [--skip-ai]
  (run from eval/, with backend/ on PYTHONPATH, or via `docker compose run --rm eval`)
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))
sys.path.insert(0, str(HERE))

from metrics import BM25, cer, recall_at_k, wer  # noqa: E402


def fmt(v, pct=True):
    if v is None:
        return "not run"
    return f"{v * 100:.1f}%" if pct else f"{v}"


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(HERE / "dataset"))
    ap.add_argument("--out", default=str(HERE / "results"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--allow-missing-ocr", action="store_true")
    ap.add_argument("--skip-ai", action="store_true")
    args = ap.parse_args()

    from app.config import get_settings
    from app.extraction import extract_pages, sniff_mime, tesseract_available
    from app.llm import AIError, estimate_cost, get_suggester

    s = get_settings()
    ds = Path(args.dataset)
    manifest = json.loads((ds / "manifest.json").read_text(encoding="utf-8"))
    samples = manifest["samples"][: args.limit or None]

    ocr_ok = tesseract_available()
    if not ocr_ok and not args.allow_missing_ocr:
        print("ERROR: Tesseract is not available, so raw OCR cannot be measured.\n"
              "Install it (or run `docker compose --profile eval run --rm eval`), "
              "or pass --allow-missing-ocr to evaluate AI only.", file=sys.stderr)
        return 2

    suggester, ai_reason = None, None
    if args.skip_ai:
        ai_reason = "skipped (--skip-ai)"
    elif s.demo_mode:
        ai_reason = "DEMO_MODE=true - refusing to report demo output as AI results"
    else:
        try:
            suggester = get_suggester()
        except AIError as e:
            ai_reason = str(e)
    if suggester is None:
        print(f"AI step not run: {ai_reason}", file=sys.stderr)

    rows = []
    for smp in samples:
        data = (ds / smp["file"]).read_bytes()
        gt = (ds / smp["ground_truth"]).read_text(encoding="utf-8").strip()
        row = {"id": smp["id"], "category": smp["category"], "file": smp["file"]}

        t0 = time.perf_counter()
        pages = extract_pages(data, sniff_mime(data))
        row["extract_s"] = round(time.perf_counter() - t0, 3)
        page = pages[0]
        raw = "\n".join(p.raw_text for p in pages)
        row["raw_source"] = page.raw_source
        row["ocr_confidence"] = page.ocr_confidence
        row["raw_text"] = raw if page.raw_source != "ocr_unavailable" else None
        row["raw_cer"] = cer(raw, gt) if row["raw_text"] is not None else None
        row["raw_wer"] = wer(raw, gt) if row["raw_text"] is not None else None

        row.update(ai_text=None, ai_cer=None, ai_wer=None, ai_s=None, prompt_tokens=None, output_tokens=None,
                   total_tokens=None, cost_usd=None, ai_error=None)
        row["ai_retries"] = 0
        if suggester is not None:
            for attempt in range(5):
                t0 = time.perf_counter()  # time the successful attempt only; retries are counted separately
                try:
                    r = suggester.suggest(page.image_png, raw, page.raw_source)
                    row["ai_s"] = round(time.perf_counter() - t0, 3)
                    row.update(ai_text=r.corrected_text, ai_cer=cer(r.corrected_text, gt),
                               ai_wer=wer(r.corrected_text, gt), prompt_tokens=r.prompt_tokens,
                               output_tokens=r.output_tokens, total_tokens=r.total_tokens,
                               cost_usd=estimate_cost(r.prompt_tokens, r.output_tokens), model=r.model, ai_error=None)
                    break
                except AIError as e:
                    row["ai_s"] = round(time.perf_counter() - t0, 3)
                    row["ai_error"] = str(e)
                    if not e.retryable or attempt == 4:
                        break
                    row["ai_retries"] += 1
                    time.sleep(min(60, 10 * 2 ** attempt))  # free-tier rate limits (429) / overload (503)
        row["total_s"] = round(row["extract_s"] + (row["ai_s"] or 0), 3)
        rows.append(row)
        print(f"{smp['id']:4} {smp['category']:11} raw CER {fmt(row['raw_cer']):>8}  AI CER {fmt(row['ai_cer']):>8}  "
              f"{row['total_s']:.2f}s  tokens {row['total_tokens'] or '-'}"
              + (f"  retries {row['ai_retries']}" if row["ai_retries"] else "")
              + (f"  ERROR {row['ai_error']}" if row["ai_error"] else ""), flush=True)

    # ---- retrieval ----
    ids = [r["id"] for r in rows]
    queries = [q for q in manifest["queries"] if all(rel in ids for rel in q["relevant"])]
    gt_docs = {r["id"]: (ds / f"{r['id']}.gt.txt").read_text(encoding="utf-8") for r in rows}
    retrieval = {"ground_truth": recall_at_k(BM25(gt_docs), queries)}
    retrieval["raw"] = recall_at_k(BM25({r["id"]: r["raw_text"] or "" for r in rows}), queries) \
        if all(r["raw_text"] is not None for r in rows) else None
    retrieval["ai"] = recall_at_k(BM25({r["id"]: r["ai_text"] or "" for r in rows}), queries) \
        if all(r["ai_text"] is not None for r in rows) else None

    # ---- aggregate ----
    cats = sorted({r["category"] for r in rows})
    by_cat = {c: {k: mean([r[k] for r in rows if r["category"] == c]) for k in ("raw_cer", "raw_wer", "ai_cer", "ai_wer")}
              for c in cats}
    overall = {k: mean([r[k] for r in rows]) for k in ("raw_cer", "raw_wer", "ai_cer", "ai_wer", "extract_s", "ai_s", "total_s")}
    tokens = sum(r["total_tokens"] or 0 for r in rows) if suggester else None
    costs = [r["cost_usd"] for r in rows]
    total_cost = sum(costs) if suggester and all(c is not None for c in costs) else None

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {"python": platform.python_version(), "platform": platform.platform(),
                        "ocr": "tesseract" if ocr_ok else "unavailable", "tesseract_lang": s.tesseract_lang,
                        "ai": s.gemini_model if suggester else f"not run: {ai_reason}",
                        "pricing_configured": s.gemini_input_usd_per_mtok is not None},
        "n_samples": len(rows), "n_queries": len(queries),
        "overall": overall, "by_category": by_cat, "recall_at_5": retrieval,
        "total_tokens": tokens, "total_cost_usd": total_cost,
        "per_document_mean": {"tokens": (tokens / len(rows)) if tokens is not None and rows else None,
                              "cost_usd": (total_cost / len(rows)) if total_cost is not None and rows else None,
                              "seconds": overall["total_s"]},
        "samples": rows,
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (out / "report.md").write_text(render_report(result), encoding="utf-8")
    print(f"\nRecall@5  raw {fmt(retrieval['raw'])}  AI {fmt(retrieval['ai'])}  ground truth {fmt(retrieval['ground_truth'])}")
    print(f"wrote {out / 'results.json'} and {out / 'report.md'}")
    return 0


def render_report(r: dict) -> str:
    e = r["environment"]
    L = [f"# DocMemory evaluation report", "",
         f"Generated {r['generated_at']} · {r['n_samples']} samples · {r['n_queries']} queries", "",
         f"- OCR: {e['ocr']} ({e['tesseract_lang']})", f"- AI: {e['ai']}",
         f"- Pricing configured: {e['pricing_configured']}", "",
         "## Accuracy (lower is better)", "", "| Category | Raw CER | AI CER | Raw WER | AI WER |", "|---|---|---|---|---|"]
    for c, m in r["by_category"].items():
        L.append(f"| {c} | {fmt(m['raw_cer'])} | {fmt(m['ai_cer'])} | {fmt(m['raw_wer'])} | {fmt(m['ai_wer'])} |")
    o = r["overall"]
    L.append(f"| **all** | **{fmt(o['raw_cer'])}** | **{fmt(o['ai_cer'])}** | **{fmt(o['raw_wer'])}** | **{fmt(o['ai_wer'])}** |")
    rc = r["recall_at_5"]
    L += ["", "## Retrieval (higher is better)", "", "| Text indexed | Recall@5 |", "|---|---|",
          f"| raw extraction | {fmt(rc['raw'])} |", f"| AI-corrected | {fmt(rc['ai'])} |",
          f"| ground truth (upper bound) | {fmt(rc['ground_truth'])} |", "",
          "## Cost and time per document", "",
          f"- Mean processing time: {o['total_s']:.2f}s (extraction {o['extract_s']:.2f}s"
          + (f", AI {o['ai_s']:.2f}s)" if o['ai_s'] is not None else ", AI not run)"),
          f"- Total tokens: {r['total_tokens'] if r['total_tokens'] is not None else 'not run'}",
          f"- Mean tokens / document: {round(r['per_document_mean']['tokens']) if r['per_document_mean']['tokens'] is not None else 'not run'}",
          f"- Total cost: {('$%.6f' % r['total_cost_usd']) if r['total_cost_usd'] is not None else 'unknown (AI not run or pricing not configured)'}",
          f"- Rate-limit/overload retries: {sum(s.get('ai_retries', 0) for s in r['samples'])} (time above excludes retry waits)",
          "", "## Per sample", "", "| id | category | source | raw CER | AI CER | raw WER | AI WER | time (s) | tokens | retries | error |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in r["samples"]:
        L.append(f"| {s['id']} | {s['category']} | {s['raw_source']} | {fmt(s['raw_cer'])} | {fmt(s['ai_cer'])} | "
                 f"{fmt(s['raw_wer'])} | {fmt(s['ai_wer'])} | {s['total_s']} | "
                 f"{s['total_tokens'] if s['total_tokens'] is not None else '-'} | {s.get('ai_retries', 0)} | {s['ai_error'] or ''} |")
    L += ["", "Handwritten and mixed samples use handwriting-style fonts (synthetic), not real handwriting."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.exit(main())
