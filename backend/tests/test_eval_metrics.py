"""Unit tests for the evaluation metrics and dataset integrity."""
import json
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[2] / "eval"
if not EVAL.exists():  # inside the docker image eval/ is mounted at /eval
    EVAL = Path("/eval")
sys.path.insert(0, str(EVAL))
metrics = pytest.importorskip("metrics")


def test_cer_wer_basic():
    assert metrics.cer("hello", "hello") == 0
    assert metrics.cer("helo", "hello") == pytest.approx(1 / 5)
    assert metrics.wer("the cat sat", "the cat sat") == 0
    assert metrics.wer("the bat sat", "the cat sat") == pytest.approx(1 / 3)
    assert metrics.wer("", "a b") == 1.0
    assert metrics.cer("a  b\n c", "a b c") == 0  # whitespace normalised


def test_case_counts():
    assert metrics.cer("Teh", "The") > 0


def test_bm25_recall():
    idx = metrics.BM25({"a": "water pump repair", "b": "garden tulips", "c": "pumps and valves"})
    assert idx.search("pump", 5)[:2] == ["a", "c"] or set(idx.search("pump", 5)[:2]) == {"a", "c"}
    assert metrics.recall_at_k(idx, [{"q": "tulips", "relevant": ["b"]}, {"q": "zebra", "relevant": ["a"]}]) == 0.5


def test_dataset_manifest_consistent():
    m = json.loads((EVAL / "dataset" / "manifest.json").read_text(encoding="utf-8"))
    ids = {s["id"] for s in m["samples"]}
    assert {s["category"] for s in m["samples"]} == {"printed", "handwritten", "mixed", "degraded"}
    for s in m["samples"]:
        assert (EVAL / "dataset" / s["file"]).exists() and (EVAL / "dataset" / s["ground_truth"]).exists()
    for q in m["queries"]:
        assert set(q["relevant"]) <= ids
    # ground truth alone must answer every query (otherwise the query set is broken)
    gt = {s["id"]: (EVAL / "dataset" / s["ground_truth"]).read_text(encoding="utf-8") for s in m["samples"]}
    assert metrics.recall_at_k(metrics.BM25(gt), m["queries"]) == 1.0
