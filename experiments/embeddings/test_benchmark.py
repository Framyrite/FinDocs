"""No torch, network or model files required in the CI job."""

import json
from pathlib import Path

from experiments.embeddings.benchmark import REVISIONS, summarize

from app.retrieval.providers import CANDIDATES


def test_synthetic_inputs():
    rows = json.loads(Path(__file__).with_name("fixtures.json").read_text())
    assert {row["format"] for row in rows} == {"txt", "pdf", "docx"}
    assert all(row["text"].strip() for row in rows)
    assert any(not row["questions"] for row in rows)
    assert set(REVISIONS) == set(CANDIDATES)
    assert all(len(revision) == 40 for revision in REVISIONS.values())
    assert CANDIDATES["BAAI/bge-m3"][2:] == ("", "")
    assert CANDIDATES["intfloat/multilingual-e5-small"][2:] == ("query: ", "passage: ")


def test_latency_and_throughput():
    assert summarize([1, 3], 2) == {"p50_ms": 2, "p95_ms": 3, "texts_per_s": 1000}
