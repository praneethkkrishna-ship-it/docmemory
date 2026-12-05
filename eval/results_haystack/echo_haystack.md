# Echo Q&A evaluation - haystack (qwen3.5:2b)

Run 2026-12-06T03:33:35 on the Northwind sample.

| Metric | Value |
|---|---|
| questions | 4 |
| passed | 4 |
| failed_or_timeout | 0 |
| keyword_recall | 1.0 |
| source_hit_rate | 1.0 |
| cite_precision | 0.61 |
| citation_cover | 0.478 |
| invalid_refs_total | 0 |
| refusal_accuracy | 1.0 |
| median_latency_s | 845.4 |
| tokens_total | 190234 |

| id | type | pass | kw recall | source hit | refusal | latency s | missing / error |
|---|---|---|---|---|---|---|---|
| f1 | factual | ✅ | 1.0 | True |  | 1027.5 |  |
| t1 | technical | ✅ | 1.0 | True |  | 845.4 |  |
| s1 | structured | ✅ | 1.0 | True |  | 634.1 |  |
| u1 | unanswerable | ✅ |  |  | True | 498.1 |  |
