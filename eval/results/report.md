# DocMemory evaluation report

Generated 2026-12-05T14:11:47.412976+00:00 · 12 samples · 12 queries

- OCR: tesseract (eng)
- AI: gemini-3.5-flash
- Pricing configured: False

## Accuracy (lower is better)

| Category | Raw CER | AI CER | Raw WER | AI WER |
|---|---|---|---|---|
| degraded | 10.3% | 0.0% | 38.1% | 0.0% |
| handwritten | 0.8% | 0.0% | 3.8% | 0.0% |
| mixed | 8.2% | 0.0% | 30.5% | 0.0% |
| printed | 0.0% | 0.0% | 0.0% | 0.0% |
| **all** | **4.8%** | **0.0%** | **18.1%** | **0.0%** |

## Retrieval (higher is better)

| Text indexed | Recall@5 |
|---|---|
| raw extraction | 100.0% |
| AI-corrected | 100.0% |
| ground truth (upper bound) | 100.0% |

## Cost and time per document

- Mean processing time: 9.64s (extraction 0.47s, AI 9.17s)
- Total tokens: 24684
- Mean tokens / document: 2057
- Total cost: unknown (AI not run or pricing not configured)
- Rate-limit/overload retries: 0 (time above excludes retry waits)

## Per sample

| id | category | source | raw CER | AI CER | raw WER | AI WER | time (s) | tokens | retries | error |
|---|---|---|---|---|---|---|---|---|---|---|
| p01 | printed | ocr | 0.0% | 0.0% | 0.0% | 0.0% | 8.428 | 2520 | 0 |  |
| p02 | printed | ocr | 0.0% | 0.0% | 0.0% | 0.0% | 7.359 | 2187 | 0 |  |
| p03 | printed | ocr | 0.0% | 0.0% | 0.0% | 0.0% | 6.307 | 2186 | 0 |  |
| h01 | handwritten | ocr | 0.5% | 0.0% | 2.7% | 0.0% | 11.519 | 2316 | 0 |  |
| h02 | handwritten | ocr | 0.0% | 0.0% | 0.0% | 0.0% | 5.564 | 1922 | 0 |  |
| h03 | handwritten | ocr | 2.0% | 0.0% | 8.7% | 0.0% | 26.936 | 1794 | 0 |  |
| m01 | mixed | ocr | 0.9% | 0.0% | 6.2% | 0.0% | 6.389 | 2130 | 0 |  |
| m02 | mixed | ocr | 10.6% | 0.0% | 38.5% | 0.0% | 5.576 | 1877 | 0 |  |
| m03 | mixed | ocr | 13.1% | 0.0% | 46.7% | 0.0% | 19.136 | 2034 | 0 |  |
| d01 | degraded | ocr | 13.1% | 0.0% | 33.3% | 0.0% | 7.805 | 2172 | 0 |  |
| d02 | degraded | ocr | 0.0% | 0.0% | 0.0% | 0.0% | 4.685 | 1713 | 0 |  |
| d03 | degraded | ocr | 17.9% | 0.0% | 81.0% | 0.0% | 5.98 | 1833 | 0 |  |

Handwritten and mixed samples use handwriting-style fonts (synthetic), not real handwriting.
