"""Gamma read pipeline. prepare() never receives a transaction."""

import math
from dataclasses import replace
from time import monotonic

from app import metrics
from app.domain.exceptions import ConflictError, IntegrityViolation
from app.domain.gamma_contracts import EmbeddingError, PreparedQuery, RetrievalResult
from app.retrieval.lexical import rank_texts
from app.retrieval.providers import checked_vector
from app.services.errors import ServiceError
from app.services.workspace_access import require_workspace

FALLBACK = {"timeout", "unavailable", "input_too_long"}


def pinned_profile(uow, scope, mode):
    if mode in ("hybrid", "vector") and scope.embedding_model_id is not None:
        return uow.embeddings.by_id(scope.embedding_model_id)
    return None


def prepare(providers, mode, text, scope, spec):
    if mode in ("lexical", "fts"):
        return PreparedQuery(mode, text, scope, None, None)
    if (spec.model_id if spec else None) != scope.embedding_model_id:
        raise IntegrityViolation("profile_mismatch")
    try:
        if spec is None:
            raise EmbeddingError("unavailable")
        vector = checked_vector(providers.get(spec).embed_query(text), spec)
        return PreparedQuery(mode, text, scope, spec.model_id, vector)
    except EmbeddingError as exc:
        if mode == "hybrid" and exc.code in FALLBACK:
            return PreparedQuery(mode, text, scope, scope.embedding_model_id, None, exc.code)
        if exc.code == "input_too_long":
            raise ServiceError("validation_error", "Запрос превышает лимит модели.") from None
        if exc.code in ("empty_input", "batch_too_large"):
            raise IntegrityViolation("embedding_input") from None
        raise ServiceError("service_unavailable", "Поиск недоступен.") from None


def rrf(*branches):
    rows, scores = {}, {}
    for branch in branches:
        seen = set()
        for rank, hit in enumerate(branch, 1):
            key = hit.chunk_id
            if key in seen:
                raise IntegrityViolation("duplicate_hit")
            seen.add(key)
            rows[key] = hit
            scores[key] = scores.get(key, 0.0) + 1 / (60 + rank)
    return tuple(
        replace(rows[k], score=scores[k], rank=i, retriever="hybrid")
        for i, k in enumerate(sorted(scores, key=lambda k: (-scores[k], k)), 1)
    )


def checked(rows, scope, *, complete=False):
    allowed = {(d.document_id, d.run_id) for d in scope.documents}
    pairs = set()
    for r in rows:
        key = (r.document_id, r.run_id)
        if key not in allowed or not math.isfinite(r.score):
            raise IntegrityViolation("invalid_hit")
        pairs.add(key)
    if complete and allowed != pairs:
        raise ConflictError("context_changed")
    return rows


def lexical(query, rows, scope, top_k):
    rows = sorted(rows, key=lambda r: (r.document_id, r.position))
    matches = rank_texts(
        query,
        (r.content for r in rows),
        kinds=(r.anchor.kind for r in rows),
        pages=(r.anchor.page for r in rows),
        positions=(r.position for r in rows),
        single_document=len(scope.documents) == 1,
        top_k=top_k,
    )
    return tuple(replace(rows[m.index], score=m.coverage, rank=i) for i, m in enumerate(matches, 1))


def neighbors(primary, chunks, top_k):
    by_position = {(r.document_id, r.run_id, r.position): r for r in chunks}
    seen = {r.chunk_id for r in primary}
    results = list(primary)
    for r in primary:
        for pos in (r.position - 1, r.position + 1):
            row = by_position.get((r.document_id, r.run_id, pos))
            if row and row.chunk_id not in seen and row.content.strip():
                results.append(replace(row, score=0.0, rank=0, retriever="hybrid"))
                seen.add(row.chunk_id)
                if len(results) == top_k:
                    return tuple(results)
    return tuple(results)


class GammaRetriever:
    def __init__(self, *, diagnostics=False):
        self.diagnostics = diagnostics

    def search(self, uow, ctx, query, scope, top_k, *, prepared):
        start = monotonic()
        p = prepared
        vector = p.mode in ("hybrid", "vector")
        if (
            p.text != query
            or p.scope != scope
            or scope.workspace_id != ctx.workspace_id
            or not scope.documents
            or not query.strip()
            or not 1 <= top_k <= 50
            or p.mode not in ("lexical", "fts", "vector", "hybrid")
            or p.model_id != (scope.embedding_model_id if vector else None)
            or (p.fallback is not None and (p.mode != "hybrid" or p.fallback not in FALLBACK))
            or ((p.vector is not None) != (vector and p.fallback is None))
            or (p.vector is not None and p.model_id is None)
        ):
            raise IntegrityViolation("prepared_query_mismatch")
        mode = "fts" if p.fallback else p.mode
        limit = max(top_k, 30) if mode == "hybrid" else top_k
        if mode == "lexical":
            chunks = checked(uow.processing.chunks_for_scope(ctx, scope), scope, complete=True)
            hits = lexical(query, chunks, scope, top_k)
        else:
            if mode in ("fts", "hybrid"):
                hits = checked(uow.embeddings.fts(ctx, scope, query, limit), scope)
            if mode in ("vector", "hybrid"):
                semantic = checked(
                    uow.embeddings.vector(ctx, scope, p.model_id, p.vector, limit), scope
                )
                if mode == "vector":
                    hits = semantic
                else:
                    # Only use positive evidence. No lexical coverage threshold for semantic hits.
                    evidence = {r.chunk_id for r in (*hits, *semantic) if r.score > 0}
                    merged = rrf(hits, semantic)
                    hits = tuple(
                        replace(r, rank=i)
                        for i, r in enumerate(
                            (r for r in merged if r.chunk_id in evidence and r.content.strip()), 1
                        )
                    )[:top_k]
                    if hits and not self.diagnostics and len(hits) < top_k:
                        rows = checked(
                            uow.processing.chunks_for_scope(ctx, scope), scope, complete=True
                        )
                        hits = neighbors(hits, rows, top_k)
        if p.fallback:
            metrics.increment(metrics.degraded)
        return RetrievalResult(
            mode,
            tuple(hits),
            bool(p.fallback),
            p.model_id if p.vector is not None else None,
            round((monotonic() - start) * 1000),
        )


def retrieve(factory, user, providers, scope, query, mode, spec, top_k, *, diagnostics=False):
    prepared = prepare(providers, mode, query, scope, spec)
    with factory.begin(user) as uow:
        ctx = require_workspace(
            uow,
            user,
            scope.workspace_id,
            action="search.diagnostics" if diagnostics else "chat.ask",
        )
        result = GammaRetriever(diagnostics=diagnostics).search(
            uow, ctx, query, scope, top_k, prepared=prepared
        )
    meta = {
        "retriever": result.retriever,
        "requested": mode,
        "degraded": result.degraded,
        "embedding_model_id": result.embedding_model_id,
        "revision": spec.revision if result.embedding_model_id else None,
        "latency_ms": result.latency_ms,
        "fallback": prepared.fallback,
    }
    return result, meta
