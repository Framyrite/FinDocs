"""Local-only Gamma providers. No model resolution from request data."""

import hashlib
import json
import math
import re
from array import array
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic

from app.domain.gamma_contracts import EmbeddingError, ModelSpec

CANDIDATES = {
    "intfloat/multilingual-e5-small": (384, "mean", "query: ", "passage: "),
    "intfloat/multilingual-e5-base": (768, "mean", "query: ", "passage: "),
    "BAAI/bge-m3": (1024, "cls", "", ""),
}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def profile(folder: Path, model_id: int, name: str, revision: str, *, batch=16, timeout=30000):
    """Fingerprint a dedicated, immutable, local snapshot (including tokenizer & pooling)."""
    dim, pooling, query, passage = CANDIDATES[name]
    if not re.fullmatch(r"[a-f0-9]{40}", revision) or not (folder / "model.safetensors").is_file():
        raise EmbeddingError("invalid_config")
    files = {}
    for path in folder.rglob("*"):
        if path.is_symlink() or path.suffix in {".bin", ".py", ".pt", ".pkl"}:
            raise EmbeddingError("invalid_config")
        if path.is_file():
            files[path.relative_to(folder).as_posix()] = sha256(path)
    config = json.loads((folder / "1_Pooling/config.json").read_text())
    if not config.get(f"pooling_mode_{pooling}_{'tokens' if pooling == 'mean' else 'token'}"):
        raise EmbeddingError("invalid_config")
    spec = ModelSpec(
        model_id,
        name,
        revision,
        "",
        dim,
        "sentence_transformers",
        files["tokenizer.json"],
        "v1",
        query,
        passage,
        pooling,
        True,
        512,
        batch,
        timeout,
    )
    manifest = asdict(spec)
    del manifest["model_id"]
    payload = json.dumps([manifest, files], sort_keys=True, separators=(",", ":")).encode()
    return replace(spec, digest=hashlib.sha256(payload).hexdigest())


def checked_vector(values, spec):
    try:
        vector = tuple(array("f", values))
        norm = math.hypot(*vector)
    except (ValueError, TypeError, OverflowError):
        raise EmbeddingError("invalid_output") from None
    if (
        len(vector) != spec.dimensions
        or not math.isfinite(norm)
        or norm == 0
        or (spec.normalize and abs(norm - 1) > 0.001)
    ):
        raise EmbeddingError("invalid_output")
    return vector


class SentenceEncoder:
    def __init__(self, spec, folder):
        if not folder.is_dir():
            raise EmbeddingError("unavailable")
        try:
            expected = profile(
                folder,
                spec.model_id,
                spec.name,
                spec.revision,
                batch=spec.max_batch,
                timeout=spec.timeout_ms,
            )
        except (ValueError, KeyError, OSError):
            raise EmbeddingError("invalid_config") from None
        if spec != expected:
            raise EmbeddingError("invalid_config")
        from sentence_transformers import SentenceTransformer

        self.model = SentenceTransformer(
            str(folder.resolve()), device="cpu", local_files_only=True, trust_remote_code=False
        )
        if self.model.max_seq_length < spec.max_tokens:
            raise EmbeddingError("invalid_config")

    def tokens(self, value):
        return len(self.model.tokenizer.encode(value, add_special_tokens=True, truncation=False))

    def encode(self, texts):
        # SentenceTransformer restores input order after length-based batching.
        return enumerate(
            self.model.encode(
                list(texts),
                normalize_embeddings=True,
                batch_size=len(texts),
                show_progress_bar=False,
            )
        )


class MockEncoder:
    def __init__(self, spec):
        self.spec = spec

    def tokens(self, value):
        return len(value.split()) + 2

    def encode(self, texts):
        for index, value in enumerate(texts):
            row = [0.0] * self.spec.dimensions
            for token in value.casefold().split():
                pos = int.from_bytes(hashlib.sha256(token.encode()).digest()[:4], "big")
                row[pos % len(row)] += 1
            norm = math.hypot(*row)
            yield index, [x / norm for x in row]


class Provider:
    def __init__(self, spec, load, pool, slots):
        self.spec = spec
        self.load = load
        self.pool = pool
        self.slots = slots
        self.lock = Lock()
        self.encoder = None

    def embed_query(self, text):
        return self._batch((text,), self.spec.query_prefix)[0]

    def embed_documents(self, texts):
        return self._batch(tuple(texts), self.spec.passage_prefix)

    def _batch(self, texts, prefix):
        deadline = monotonic() + self.spec.timeout_ms / 1000
        if not texts:
            return ()
        if len(texts) > self.spec.max_batch:
            raise EmbeddingError("batch_too_large")
        if any(not isinstance(t, str) or not t.strip() for t in texts):
            raise EmbeddingError("empty_input")
        if not self.slots.acquire(timeout=max(0, deadline - monotonic())):
            raise EmbeddingError("timeout")
        try:
            future = self.pool.submit(self._encode, tuple(prefix + t for t in texts))
        except RuntimeError:
            self.slots.release()
            raise EmbeddingError("unavailable") from None
        # A timed-out inference still occupies its slot until it actually exits.
        future.add_done_callback(lambda _: self.slots.release())
        try:
            return future.result(timeout=max(0, deadline - monotonic()))
        except TimeoutError:
            future.cancel()
            raise EmbeddingError("timeout") from None
        except EmbeddingError:
            raise
        except Exception:
            raise EmbeddingError("unavailable") from None

    def _encode(self, texts):
        with self.lock:
            if self.encoder is None:
                self.encoder = self.load(self.spec)
        if any(self.encoder.tokens(t) > self.spec.max_tokens for t in texts):
            raise EmbeddingError("input_too_long")
        output = []
        for index, vector in self.encoder.encode(texts):
            if index != len(output):
                raise EmbeddingError("invalid_output")
            output.append(checked_vector(vector, self.spec))
        if len(output) != len(texts):
            raise EmbeddingError("invalid_output")
        return tuple(output)


class Providers:
    def __init__(self, config):
        self.config = config
        self.pool = ThreadPoolExecutor(max_workers=config.embedding_concurrency)
        self.slots = BoundedSemaphore(config.embedding_concurrency)
        self.get = lru_cache(maxsize=3)(self._get)

    def _get(self, spec):
        if (
            spec.provider != self.config.embedding_provider
            or spec.distance != "cosine"
            or spec.dimensions not in (384, 768, 1024)
            or min(spec.max_tokens, spec.max_batch, spec.timeout_ms, spec.model_id) < 1
            or spec.timeout_ms >= 86400000
        ):
            raise EmbeddingError("invalid_config")
        if spec.provider == "mock" and self.config.env in ("dev", "test"):
            return Provider(spec, MockEncoder, self.pool, self.slots)
        if spec.provider != "sentence_transformers":
            raise EmbeddingError("invalid_config")
        return Provider(
            spec,
            lambda s: SentenceEncoder(s, self.config.embedding_dir / str(s.model_id)),
            self.pool,
            self.slots,
        )

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
