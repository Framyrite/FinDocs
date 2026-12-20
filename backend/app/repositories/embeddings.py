"""PostgreSQL storage for exact, run-scoped Gamma retrieval."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, fields
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.domain.chats import ResolvedScope
from app.domain.common import AccessContext
from app.domain.documents import ProcessingRunResult, PublishOutcome
from app.domain.embeddings import ModelSpec, PublishGuard, Registry, RegistryChanged, Vector
from app.domain.exceptions import ConflictError, IntegrityViolation, LeaseLost, NotFound
from app.domain.jobs import JobLease
from app.domain.retrieval import RetrievedChunk
from app.repositories.chats import _anchor_from_json

if TYPE_CHECKING:
    from app.repositories.uow import UnitOfWork

_COLUMNS = ", ".join("id" if f.name == "model_id" else f.name for f in fields(ModelSpec))
_VALUES = ", ".join(":" + f.name for f in fields(ModelSpec))
_CHUNK = """c.id AS chunk_id,c.block_id,c.document_id,c.run_id,c.position,c.content,
            c.start_char,c.end_char,c.anchor"""
_SCOPE = """
    FROM findocs.chunks c
    JOIN unnest(CAST(:docs AS uuid[]),CAST(:runs AS uuid[])) s(doc,run)
        ON (c.document_id,c.run_id)=(s.doc,s.run)
    JOIN findocs.documents d ON d.id=c.document_id
        AND d.workspace_id=:ws AND d.deleted_at IS NULL
    JOIN findocs.workspaces w ON w.id=d.workspace_id AND w.status IN ('active','archived')
"""
_FILTER = """c.workspace_id=:ws AND findocs.app_current_user_id()=:uid
            AND findocs.app_is_member(:ws)"""
_FTS = text(f"""
    WITH q AS (SELECT findocs.fts_or_query(:query) AS terms)
    SELECT {_CHUNK}, ts_rank_cd(c.tsv,q.terms) AS score
    {_SCOPE} CROSS JOIN q WHERE {_FILTER} AND c.tsv @@ q.terms
    ORDER BY score DESC, c.id LIMIT :limit
""")
_VECTOR = {
    dim: text(f"""
    SELECT {_CHUNK}, 1-(e.embedding <=> CAST(:vec AS public.vector({dim}))) AS score
    {_SCOPE} JOIN findocs.chunk_embeddings e ON e.chunk_id=c.id AND e.model_id=:mid
    JOIN findocs.embedding_models m ON m.id=e.model_id AND (m.status='active'
        OR (m.status='retired' AND m.activated_at IS NOT NULL
            AND m.retired_at > clock_timestamp()-interval '24 hours'))
    WHERE {_FILTER} ORDER BY score DESC,c.id LIMIT :limit
""")
    for dim in (384, 768, 1024)
}


def _spec(row):
    return ModelSpec(
        **{
            f.name: row.id if f.name == "model_id" else getattr(row, f.name)
            for f in fields(ModelSpec)
        }
    )


def _encode(spec: ModelSpec, vector: Sequence[float]) -> str:
    if len(vector) != spec.dimensions:
        raise IntegrityViolation("embedding_dimension_mismatch")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm <= 0 or (spec.normalize and abs(norm - 1) > 0.001):
        raise IntegrityViolation("invalid_embedding_norm")
    return json.dumps(vector, allow_nan=False)


def _chunks(rows, mode):
    return tuple(
        RetrievedChunk(
            **{
                **{
                    k: v
                    for k, v in row._mapping.items()
                    if k not in ("allowed", "available", "model_ok")
                },
                "anchor": _anchor_from_json(row.anchor),
            },
            rank=i,
            retriever=mode,
        )
        for i, row in enumerate(rows, 1)
    )


class PgEmbeddingRepository:
    def __init__(self, conn: Connection):
        self.conn = conn

    def profiles(self) -> Registry:
        rows = self.conn.execute(
            text("""
            SELECT r.epoch,m.* FROM findocs.embedding_registry r
            LEFT JOIN findocs.embedding_models m ON m.status IN ('active','building')
        """)
        ).all()
        models = {r.status: _spec(r) for r in rows if r.id is not None}
        return Registry(rows[0].epoch, models.get("active"), models.get("building"))

    def by_id(self, model_id: int) -> ModelSpec:
        row = self.conn.execute(
            text("SELECT * FROM findocs.embedding_models WHERE id=:mid"), {"mid": model_id}
        ).one_or_none()
        if row is None:
            raise NotFound("embedding_model_not_found")
        return _spec(row)

    def register(self, spec: ModelSpec) -> None:
        self.conn.execute(
            text(
                f"INSERT INTO findocs.embedding_models ({_COLUMNS}) "
                f"VALUES ({_VALUES}) ON CONFLICT (id) DO NOTHING"
            ),
            asdict(spec),
        )
        if self.by_id(spec.model_id) != spec:
            raise IntegrityViolation("model_profile_conflict")

    def _transition(self, model_id: int, action: str) -> None:
        self.conn.execute(
            text("SELECT findocs.transition_model(CAST(:mid AS smallint),:action)"),
            {"mid": model_id, "action": action},
        )

    def start_build(self, model_id: int) -> None:
        self._transition(model_id, "start")

    def activate(self, model_id: int) -> None:
        self._transition(model_id, "activate")

    def cancel_build(self, model_id: int) -> None:
        self._transition(model_id, "cancel")

    def cleanup_retired(self, limit: int) -> int:
        return self.conn.scalar(text("SELECT findocs.cleanup_retired(:n)"), {"n": limit})

    def missing_count(self, model_id: int) -> int:
        return self.conn.scalar(
            text("""
            SELECT count(*) FROM findocs.chunks c JOIN findocs.documents d
              ON d.active_run_id=c.run_id WHERE d.deleted_at IS NULL
              AND NOT EXISTS (SELECT FROM findocs.chunk_embeddings e
                WHERE e.chunk_id=c.id AND e.model_id=:mid)
        """),
            {"mid": model_id},
        )

    def publish_run(
        self, uow: UnitOfWork, lease: JobLease, run: ProcessingRunResult, *, guard: PublishGuard
    ) -> PublishOutcome:
        if uow.conn is not self.conn:
            raise IntegrityViolation("foreign_transaction")
        return uow.processing.publish_run(uow, lease, run, guard=guard)

    def lock_profiles(self) -> Registry:
        self.conn.execute(text("SELECT findocs.lock_registry()"))
        return self.profiles()

    def insert_vectors(
        self, spec: ModelSpec, run_id: UUID, rows: Mapping[UUID, Sequence[float]]
    ) -> int:
        if not rows:
            return 0
        data = [{"id": str(cid), "vec": _encode(spec, v)} for cid, v in rows.items()]
        params = {"data": json.dumps(data), "run": run_id, "mid": spec.model_id}
        result = self.conn.execute(
            text("""
            INSERT INTO findocs.chunk_embeddings
                (workspace_id,document_id,run_id,chunk_id,model_id,embedding)
            SELECT c.workspace_id,c.document_id,c.run_id,c.id,:mid,CAST(b.vec AS public.vector)
            FROM jsonb_to_recordset(CAST(:data AS jsonb)) b(id uuid,vec text)
            JOIN findocs.chunks c ON c.id=b.id AND c.run_id=:run
            ON CONFLICT (chunk_id,model_id) DO NOTHING
        """),
            params,
        )
        if result.rowcount != len(rows):
            matched = self.conn.scalar(
                text("""
                SELECT count(*) FROM jsonb_to_recordset(CAST(:data AS jsonb)) b(id uuid,vec text)
                JOIN findocs.chunk_embeddings e ON e.chunk_id=b.id AND e.run_id=:run
                AND e.model_id=:mid AND e.embedding=CAST(b.vec AS public.vector)
            """),
                params,
            )
            if matched != len(rows):
                raise IntegrityViolation("embedding_conflict")
        return result.rowcount

    def _backfill(self, lease, model_id, run_id):
        spec = self.lock_profiles().building
        if spec is None or spec.model_id != model_id:
            raise RegistryChanged
        params = {
            "doc": lease.document_id,
            "ws": lease.workspace_id,
            "run": run_id,
            "mid": model_id,
            "job": lease.job_id,
            "token": lease.lease_token,
        }
        current = self.conn.scalar(
            text("""
            SELECT active_run_id FROM findocs.documents WHERE id=:doc AND workspace_id=:ws
                AND deleted_at IS NULL FOR UPDATE
        """),
            params,
        )
        valid = self.conn.scalar(
            text("""
            SELECT true FROM findocs.jobs WHERE id=:job AND lease_token=:token
              AND status='running' AND NOT cancel_requested AND lease_until>clock_timestamp()
              AND document_id=:doc AND workspace_id=:ws AND kind='embed_backfill'
              AND payload->>'model_id'=CAST(:mid AS text)
              AND payload->>'run_id'=CAST(:run AS text) FOR UPDATE
        """),
            params,
        )
        if not valid:
            raise LeaseLost("lease_lost")
        return spec if current == run_id else None

    def missing_chunks(
        self, lease: JobLease, model_id: int, run_id: UUID, limit: int
    ) -> tuple[RetrievedChunk, ...]:
        if not self._backfill(lease, model_id, run_id):
            return ()
        return _chunks(
            self.conn.execute(
                text(f"""
            SELECT {_CHUNK},0.0::float AS score FROM findocs.chunks c WHERE c.run_id=:run
            AND NOT EXISTS (SELECT FROM findocs.chunk_embeddings e
                WHERE e.chunk_id=c.id AND e.model_id=:mid)
            ORDER BY c.position LIMIT :n
        """),
                {"run": run_id, "mid": model_id, "n": limit},
            ),
            "vector",
        )

    def write_backfill(
        self, lease: JobLease, model_id: int, run_id: UUID, rows: Mapping[UUID, Vector]
    ) -> int:
        spec = self._backfill(lease, model_id, run_id)
        if not spec:
            return 0
        count = self.insert_vectors(spec, run_id, rows)
        self._backfill(lease, model_id, run_id)
        return count

    def _search(self, stmt, ctx, scope, limit, mode, **params):
        if ctx.workspace_id != scope.workspace_id:
            raise NotFound("workspace_not_found")
        pairs = sorted({(d.document_id, d.run_id) for d in scope.documents})
        model_check = (
            """
            EXISTS (SELECT 1 FROM findocs.embedding_models m WHERE m.id=:mid
              AND (m.status='active' OR (m.status='retired' AND m.activated_at IS NOT NULL
                AND m.retired_at > clock_timestamp()-interval '24 hours')))
        """
            if mode == "vector"
            else "true"
        )
        statement = text(f"""
            WITH validation AS (
              SELECT COALESCE(findocs.app_current_user_id()=:uid
                AND findocs.app_is_member(:ws), false) AS allowed,
                (SELECT count(*) FROM
                   unnest(CAST(:docs AS uuid[]), CAST(:runs AS uuid[])) s(doc,run)
                 JOIN findocs.documents d ON d.id=s.doc AND d.workspace_id=:ws
                   AND d.deleted_at IS NULL
                 JOIN findocs.workspaces w ON w.id=d.workspace_id
                   AND w.status IN ('active','archived')
                 JOIN findocs.processing_runs r ON r.id=s.run AND r.document_id=d.id
                   AND r.workspace_id=d.workspace_id) = :pair_count AS available,
                {model_check} AS model_ok
            )
            SELECT hits.*, validation.allowed, validation.available, validation.model_ok
            FROM validation LEFT JOIN LATERAL ({stmt.text}) hits
              ON validation.allowed AND validation.available AND validation.model_ok
            ORDER BY hits.score DESC, hits.chunk_id
        """)
        rows = self.conn.execute(
            statement,
            dict(
                params,
                ws=ctx.workspace_id,
                uid=ctx.user_id,
                docs=[p[0] for p in pairs],
                runs=[p[1] for p in pairs],
                pair_count=len(pairs),
                limit=limit,
            ),
        ).all()
        if not rows[0].allowed:
            raise NotFound("workspace_not_found")
        if not rows[0].available or not rows[0].model_ok:
            raise ConflictError("context_changed")
        return _chunks((r for r in rows if r.chunk_id is not None), mode)

    def fts(
        self, ctx: AccessContext, scope: ResolvedScope, query: str, limit: int
    ) -> tuple[RetrievedChunk, ...]:
        return self._search(_FTS, ctx, scope, limit, "fts", query=query)

    def vector(
        self, ctx: AccessContext, scope: ResolvedScope, model_id: int, vector: Vector, limit: int
    ) -> tuple[RetrievedChunk, ...]:
        if scope.embedding_model_id != model_id:
            raise IntegrityViolation("scope_model_mismatch")
        try:
            spec = self.by_id(model_id)
        except NotFound:
            allowed = self.conn.scalar(
                text("SELECT findocs.app_current_user_id()=:uid AND findocs.app_is_member(:ws)"),
                {"uid": ctx.user_id, "ws": ctx.workspace_id},
            )
            if ctx.workspace_id != scope.workspace_id or not allowed:
                raise NotFound("workspace_not_found") from None
            raise ConflictError("context_changed") from None
        return self._search(
            _VECTOR[spec.dimensions],
            ctx,
            scope,
            limit,
            "vector",
            mid=model_id,
            vec=_encode(spec, vector),
        )
