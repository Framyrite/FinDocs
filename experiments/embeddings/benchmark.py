"""Offline synthetic microbenchmark. Run from repository root with PYTHONPATH=backend."""

import argparse
import json
import math
import platform
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from statistics import median
from time import perf_counter

from app.retrieval.providers import SentenceEncoder, profile

REVISIONS = {
    "intfloat/multilingual-e5-small": "614241f622f53c4eeff9890bdc4f31cfecc418b3",
    "intfloat/multilingual-e5-base": "d128750597153bb5987e10b1c3493a34e5a4502a",
    "BAAI/bge-m3": "5617a9f61b028005a4858fdac845db406aefb181",
}


def summarize(xs, count):
    return {
        "p50_ms": median(xs),
        "p95_ms": sorted(xs)[math.ceil(len(xs) * 0.95) - 1],
        "texts_per_s": 1000 * count * len(xs) / sum(xs),
    }


def run(folder, name, n):
    import psutil

    from app.retrieval.providers import checked_vector

    spec = profile(folder, 1, name, REVISIONS[name])
    data = json.loads(Path(__file__).with_name("fixtures.json").read_text())
    proc = psutil.Process()
    started = perf_counter()
    model = SentenceEncoder(spec, folder)
    cold = 1000 * (perf_counter() - started)
    docs = [spec.passage_prefix + d["text"] for d in data]
    questions = [(i, spec.query_prefix + q) for i, d in enumerate(data) for q in d["questions"]]

    def encode(batch):
        if any(not t.strip() or model.tokens(t) > spec.max_tokens for t in batch):
            raise ValueError("invalid input")
        rows = list(model.encode(batch))
        if [i for i, _ in rows] != list(range(len(batch))):
            raise ValueError("order or count")
        return [checked_vector(v, spec) for _, v in rows]

    vectors = encode(docs)
    hits = 0
    for target, q in questions:
        (query,) = encode([q])
        hits += target == max(range(len(docs)), key=lambda i: math.sumprod(query, vectors[i]))

    def measure(batches):
        values = []
        for i in range(n):
            t = perf_counter()
            encode(batches[i % len(batches)])
            values.append(1000 * (perf_counter() - t))
        return summarize(values, len(batches[0]))

    proc.cpu_percent()
    return {
        "model": asdict(spec),
        "cold_ms": cold,
        "hits": hits,
        "questions": len(questions),
        "batch_size": len(docs),
        "chars": list(map(len, docs)),
        "repeats": n,
        "query": measure([[q] for _, q in questions]),
        "batch": measure([docs]),
        "cpu_percent": proc.cpu_percent(),
        "rss_mb": proc.memory_info().rss / 2**20,
        "os": platform.platform(),
        "cpu": platform.processor(),
        "ram_gib": psutil.virtual_memory().total / 2**30,
        "versions": {
            k: version(k) for k in ("torch", "transformers", "sentence-transformers", "tokenizers")
        },
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("--model", choices=REVISIONS, default=next(iter(REVISIONS)))
    p.add_argument("--repeats", type=int, default=20)
    a = p.parse_args()
    print(json.dumps(run(a.folder, a.model, a.repeats), indent=2))
