"""Registry transitions are global. Use a disposable Gamma database for this scenario."""

import hashlib
import os
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import test_a5_chats_scope as storage_tests
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_a5_chats_scope import _publish_txt

from app.domain.chats import WorkspaceScope
from app.domain.common import AccessContext
from app.domain.embeddings import ModelSpec, RegistryChanged
from app.domain.exceptions import ConflictError, IntegrityViolation, LeaseLost, NotFound
from app.repositories.blobs import LocalBlobStorage
from app.repositories.embeddings import _encode

uow_factory = storage_tests.uow_factory
MODEL = ModelSpec(
    1, "mock", "v1", "a" * 64, 384, "mock", "b" * 64, "v1", "", "", "mean", True, 512, 16, 500
)
V = (1.0,) + (0.0,) * 383


@pytest.mark.parametrize(
    "bad", [(), (0.0,) * 384, (float("nan"),) * 384, (float("inf"),) * 384, (2.0,) * 384]
)
def test_invalid_vectors(bad):
    with pytest.raises(IntegrityViolation):
        _encode(MODEL, bad)


@pytest.mark.skipif(os.getenv("FINDOCS_A8_DISPOSABLE") != "1", reason="requires disposable A8 DB")
def test_gamma_lifecycle(uow_factory, tmp_path):
    uid, ws, doc = uuid4(), uuid4(), uuid4()
    ctx = AccessContext(uid, ws, "owner", "active")
    storage = LocalBlobStorage(tmp_path)
    with uow_factory.begin() as u:
        u.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws,
            email=f"{uid}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=hashlib.sha256(uid.bytes).digest(),
            display_name="Gamma",
            now=datetime.now(UTC),
        )
        u.commit()
    run = _publish_txt(uow_factory, storage, ctx, doc, "test.txt", "Договор поставки")
    with uow_factory.begin(uid) as u:
        scope = u.scope.resolve(u, ctx, WorkspaceScope())
        assert u.embeddings.fts(ctx, scope, "договора", 5)[0].run_id == run
        stale = replace(scope, documents=(replace(scope.documents[0], run_id=uuid4()),))
        with pytest.raises(ConflictError, match="context_changed"):
            u.embeddings.fts(ctx, stale, "договора", 5)
    with uow_factory.begin_service() as u:
        u.embeddings.register(MODEL)
        u.embeddings.register(MODEL)
        u.commit()
    for action in ("start_build", "activate"):
        with uow_factory.begin_service() as publisher:
            publisher.embeddings.lock_profiles()
            with (
                pytest.raises(DBAPIError, match="lock timeout"),
                uow_factory.begin_service() as other,
            ):
                other.conn.execute(text("SET LOCAL lock_timeout='100ms'"))
                getattr(other.embeddings, action)(1)
        if action == "start_build":
            with uow_factory.begin_service() as u:
                u.embeddings.start_build(1)
                u.embeddings.start_build(1)
                assert u.embeddings.profiles().building == MODEL
                assert u.embeddings.profiles().epoch == 1
                u.commit()
    with (
        pytest.raises(DBAPIError, match="model_coverage_incomplete"),
        uow_factory.begin_service() as u,
    ):
        u.embeddings.activate(1)
    _fill_and_activate(uow_factory, 1)
    with pytest.raises(IntegrityViolation, match="coverage"):
        _publish_txt(uow_factory, storage, ctx, uuid4(), "bad.txt", "Договор", vectors={})
    second = _publish_txt(
        uow_factory, storage, ctx, uuid4(), "next.txt", "Договор", vectors={1: [V]}
    )
    with uow_factory.begin(uid) as u:
        scope = u.scope.resolve(u, ctx, WorkspaceScope())
        hits = u.embeddings.vector(ctx, scope, 1, V, 5)
        assert {h.run_id for h in hits} == {run, second}
        assert [h.rank for h in hits] == [1, 2]
    with uow_factory.begin(uuid4()) as u:
        with pytest.raises(NotFound, match="workspace_not_found"):
            u.embeddings.vector(ctx, scope, 1, V, 5)
        assert not u.conn.scalar(text("SELECT count(*) FROM findocs.chunk_embeddings"))
    with uow_factory.begin_service() as u:
        u.embeddings.register(replace(MODEL, model_id=2, digest="c" * 64))
        u.embeddings.start_build(2)
        u.embeddings.cancel_build(2)
        assert u.embeddings.profiles().active == MODEL
        assert u.embeddings.profiles().building is None
        assert u.embeddings.cleanup_retired(10) == 0

        u.embeddings.register(replace(MODEL, model_id=3, digest="d" * 64))
        prior_epoch = u.embeddings.profiles().epoch
        u.embeddings.start_build(3)
        u.commit()
    stale_doc = uuid4()
    with pytest.raises(RegistryChanged):
        _publish_txt(
            uow_factory,
            storage,
            ctx,
            stale_doc,
            "stale.txt",
            "Договор",
            vectors={1: [V]},
            epoch=prior_epoch,
        )
    with uow_factory.begin_service() as u:
        assert not u.conn.scalar(
            text("SELECT count(*) FROM findocs.processing_runs WHERE document_id=:doc"),
            {"doc": stale_doc},
        )
    with pytest.raises(IntegrityViolation, match="coverage"):
        _publish_txt(uow_factory, storage, ctx, uuid4(), "partial.txt", "Договор", vectors={1: [V]})
    _publish_txt(
        uow_factory, storage, ctx, uuid4(), "both.txt", "Договор", vectors={1: [V], 3: [V]}
    )
    _fill_and_activate(uow_factory, 3)
    with uow_factory.begin(uid) as u:
        assert len(u.embeddings.vector(ctx, scope, 1, V, 5)) == 2
        latest = u.scope.resolve(u, ctx, WorkspaceScope())
        assert latest.embedding_model_id == 3
        assert len(u.embeddings.vector(ctx, latest, 3, V, 5)) == 3
    with uow_factory.begin_service() as u:
        assert u.embeddings.cleanup_retired(10) == 0


def _fill_and_activate(uow_factory, mid):
    with uow_factory.begin_service() as u:
        while lease := u.jobs.claim("a8", frozenset({"embed_backfill"})):
            rid = UUID(lease.payload["run_id"])
            chunks = u.embeddings.missing_chunks(lease, mid, rid, 1000)
            rows = {c.chunk_id: V for c in chunks}
            with pytest.raises(LeaseLost):
                u.embeddings.write_backfill(replace(lease, lease_token=uuid4()), mid, rid, rows)
            assert u.embeddings.write_backfill(lease, mid, rid, rows) == len(rows)
            assert u.embeddings.write_backfill(lease, mid, rid, rows) == 0
            assert not u.embeddings.missing_chunks(lease, mid, rid, 1000)
        assert u.embeddings.missing_count(mid) == 0
        u.embeddings.activate(mid)
        u.commit()
