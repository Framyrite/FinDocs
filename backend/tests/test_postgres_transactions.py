from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.api.v1.postgres import document_view
from app.domain.chats import CompleteOutcome, GenerationOutput, WorkspaceScope
from app.domain.common import AccessContext
from app.domain.exceptions import LeaseLost
from app.domain.jobs import JobLease
from app.repositories.blobs import LocalBlobStorage
from app.repositories.chats import PgChatRepository
from app.repositories.db import create_db_engine
from app.repositories.documents import PgDocumentRepository
from app.repositories.jobs import PgJobRepository
from app.repositories.processing import PgProcessingRepository
from app.repositories.uow import UnitOfWorkFactory
from app.worker import Worker, run_iteration

pytestmark = pytest.mark.skipif(
    os.getenv("FINDOCS_REQUIRE_DB_TESTS") != "1",
    reason="DB integration tests disabled",
)


@pytest.fixture()
def uow_factory():
    app_url = os.environ["FINDOCS_TEST_APP_DATABASE_URL"]
    worker_url = os.environ["FINDOCS_TEST_WORKER_DATABASE_URL"]
    app_eng = create_db_engine(app_url)
    worker_eng = create_db_engine(worker_url)
    try:
        yield UnitOfWorkFactory(app_eng, worker_eng), worker_eng
    finally:
        app_eng.dispose()
        worker_eng.dispose()


def _seed_user(factory: UnitOfWorkFactory):
    uid = uuid4()
    ws_id = uuid4()
    email = f"tx_{uid.hex[:10]}@example.com"
    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "INSERT INTO findocs.users (id, email, password_hash, display_name) "
                "VALUES (:id, :email, 'hash', 'User')"
            ),
            {"id": uid, "email": email},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspaces "
                "(id, name, kind, personal_owner_id, created_by) "
                "VALUES (:ws, 'Personal', 'personal', :uid, :uid)"
            ),
            {"ws": ws_id, "uid": uid},
        )
        uow.conn.execute(
            text("INSERT INTO findocs.workspace_usage (workspace_id) VALUES (:ws)"),
            {"ws": ws_id},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role, added_by) "
                "VALUES (:ws, :uid, 'owner', :uid)"
            ),
            {"ws": ws_id, "uid": uid},
        )
        uow.commit()
    return uid, ws_id


def _seed_doc_and_job(
    factory: UnitOfWorkFactory, uid, ws_id, *, attempts: int = 3, max_attempts: int = 3
):
    doc_id = uuid4()
    job_id = uuid4()
    lease_tok = uuid4()
    skey = f"ws/{ws_id}/doc/{doc_id}/original"
    sha = b"\x01" * 32
    past = datetime.now(UTC) - timedelta(minutes=5)
    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "INSERT INTO findocs.blob_objects "
                "(storage_key, workspace_id, kind, state, size_bytes, sha256) "
                "VALUES (:key, :ws, 'original', 'committed', 128, :sha)"
            ),
            {"key": skey, "ws": ws_id, "sha": sha},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.documents "
                "(id, workspace_id, uploaded_by, filename, format, "
                "size_bytes, sha256, storage_key, status) "
                "VALUES (:id, :ws, :uid, 'doc.pdf', 'pdf', 128, :sha, :key, 'uploaded')"
            ),
            {"id": doc_id, "ws": ws_id, "uid": uid, "sha": sha, "key": skey},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.jobs "
                "(id, kind, dedup_key, workspace_id, document_id, status, attempts, max_attempts, "
                "lease_token, lease_until, locked_by) "
                "VALUES (:jid, 'process_document', :dkey, :ws, :doc, 'running', :att, :m_att, "
                ":tok, :until, 'w1')"
            ),
            {
                "jid": job_id,
                "dkey": f"process_document:{doc_id}",
                "ws": ws_id,
                "doc": doc_id,
                "att": attempts,
                "m_att": max_attempts,
                "tok": lease_tok,
                "until": past,
            },
        )
        uow.commit()
    return doc_id, job_id


def test_reap_expired_last_attempt_vs_soft_delete_no_deadlock(uow_factory) -> None:
    factory, _ = uow_factory
    uid, ws_id = _seed_user(factory)
    doc_id, job_id = _seed_doc_and_job(factory, uid, ws_id, attempts=3, max_attempts=3)
    ctx = AccessContext(user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active")

    def _reap() -> int:
        with factory.begin_service() as uow:
            res = PgJobRepository(uow.conn).reap_expired()
            uow.commit()
            return res

    def _delete() -> None:
        with factory.begin(user_id=uid) as uow:
            PgDocumentRepository(uow.conn).soft_delete(ctx, doc_id)
            uow.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_reap)
        f2 = pool.submit(_delete)
        f1.result(timeout=10)
        f2.result(timeout=10)

    with factory.begin_service() as uow:
        doc = uow.conn.execute(
            text("SELECT deleted_at FROM findocs.documents WHERE id = :id"),
            {"id": doc_id},
        ).one()
        job = uow.conn.execute(
            text("SELECT status FROM findocs.jobs WHERE id = :id"),
            {"id": job_id},
        ).one()
    assert doc.deleted_at is not None
    assert job.status in ("failed", "cancelled")


def test_reaper_skips_locked_document_and_reaps_other_jobs(uow_factory) -> None:
    factory, worker_engine = uow_factory
    uid, ws_id = _seed_user(factory)
    busy_doc, busy_job = _seed_doc_and_job(factory, uid, ws_id)
    other_doc, other_job = _seed_doc_and_job(factory, uid, ws_id)
    missing_doc, orphan_job = _seed_doc_and_job(factory, uid, ws_id)
    with factory.begin_service() as uow:
        uow.conn.execute(text("DELETE FROM findocs.documents WHERE id = :id"), {"id": missing_doc})
        uow.commit()

    # Hold a real row lock on one connection while the reaper uses another.
    with worker_engine.begin() as locker:
        locker.execute(
            text("SELECT id FROM findocs.documents WHERE id = :id FOR UPDATE"), {"id": busy_doc}
        )
        with worker_engine.begin() as reaper:
            reaper.execute(text("SET LOCAL statement_timeout = '1s'"))
            for _ in range(2):
                assert PgJobRepository(reaper).reap_expired(limit=1) == 1
        with worker_engine.connect() as observer:
            states = dict(
                observer.execute(
                    text(
                        "SELECT id, status FROM findocs.jobs WHERE id IN (:busy, :other, :orphan)"
                    ),
                    {"busy": busy_job, "other": other_job, "orphan": orphan_job},
                ).all()
            )
        assert states == {busy_job: "running", other_job: "failed", orphan_job: "failed"}

        ctx = AccessContext(
            user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active"
        )
        with factory.begin_service() as uow:
            code = uow.conn.execute(
                text("SELECT last_error_code FROM findocs.jobs WHERE id = :id"), {"id": other_job}
            ).scalar_one()
            view = document_view(uow.documents.get(ctx, other_doc), ctx)
        assert code == "lease_expired"
        assert view["error_code"] == "processing_failed"
        assert view["error_message"]

        with factory.begin_service() as uow:
            uow.conn.execute(
                text("UPDATE findocs.documents SET error_code = 'lease_expired' WHERE id = :id"),
                {"id": other_doc},
            )
            uow.commit()
        with factory.begin_service() as uow:
            legacy_view = document_view(uow.documents.get(ctx, other_doc), ctx)
        assert legacy_view["error_code"] == "processing_failed"
        assert legacy_view["error_message"] == view["error_message"]

    with worker_engine.begin() as reaper:
        PgJobRepository(reaper).reap_expired()
    with worker_engine.connect() as observer:
        assert (
            observer.execute(
                text("SELECT status FROM findocs.jobs WHERE id = :id"), {"id": busy_job}
            ).scalar_one()
            == "failed"
        )


def test_reaper_rotates_past_entire_locked_page(uow_factory) -> None:
    factory, worker_engine = uow_factory
    uid, ws = _seed_user(factory)
    busy = [_seed_doc_and_job(factory, uid, ws) for _ in range(101)]
    _, free_job = _seed_doc_and_job(factory, uid, ws)
    with worker_engine.begin() as locker:
        locker.execute(
            text("SELECT id FROM findocs.documents WHERE id = ANY(:ids) FOR UPDATE"),
            {"ids": [doc for doc, _ in busy]},
        ).all()
        with worker_engine.begin() as conn:
            count, cursor = PgJobRepository(conn).reap_expired_page(limit=1)
        assert count == 0
        assert cursor is not None
        with worker_engine.begin() as conn:
            count, cursor = PgJobRepository(conn).reap_expired_page(limit=1, after=cursor)
            status = conn.execute(
                text("SELECT status FROM findocs.jobs WHERE id=:id"), {"id": free_job}
            ).scalar_one()
        assert (count, cursor, status) == (1, None, "failed")
    with worker_engine.begin() as conn:
        assert PgJobRepository(conn).reap_expired(limit=200) >= len(busy)


def test_claim_times_out_while_queue_table_is_locked(uow_factory):
    factory, worker_engine = uow_factory

    def claim():
        with factory.begin_service() as uow:
            return uow.jobs.claim(
                "test-worker", frozenset({"process_document"}), statement_timeout_ms=100
            )

    with worker_engine.begin() as locker, ThreadPoolExecutor(max_workers=1) as pool:
        locker.execute(text("LOCK TABLE findocs.jobs IN ACCESS EXCLUSIVE MODE"))
        result = pool.submit(claim)
        try:
            with pytest.raises(DBAPIError) as error:
                result.result(timeout=3)
            assert error.value.orig.sqlstate == "57014"
        finally:
            locker.rollback()


@pytest.mark.usefixtures("isolated_worker_queue")
def test_worker_defers_locked_document_without_using_attempt(tmp_path, uow_factory):
    factory, worker_engine = uow_factory
    uid, ws = _seed_user(factory)
    doc, job = _seed_doc_and_job(factory, uid, ws, attempts=2, max_attempts=3)
    with worker_engine.begin() as conn:
        conn.execute(
            text("""
                UPDATE findocs.jobs SET status='queued', lease_token=NULL, lease_until=NULL,
                    locked_by=NULL, run_after='1900-01-01' WHERE id=:job
            """),
            {"job": job},
        )
    worker = Worker(factory, LocalBlobStorage(tmp_path))
    with worker_engine.begin() as locker, ThreadPoolExecutor(max_workers=1) as pool:
        locker.execute(
            text("SELECT id FROM findocs.documents WHERE id=:id FOR UPDATE"), {"id": doc}
        )
        result = pool.submit(worker.run_one)
        # Release the lock even if a broken worker never sets a timeout.
        try:
            assert result.result(timeout=4)
        finally:
            locker.rollback()

    with worker_engine.begin() as conn:
        row = conn.execute(
            text("""
                SELECT status, attempts, run_after > now() AS deferred, lease_token
                FROM findocs.jobs WHERE id=:job
            """),
            {"job": job},
        ).one()
        assert tuple(row) == ("queued", 2, True, None)
        conn.execute(text("UPDATE findocs.jobs SET status='cancelled' WHERE id=:job"), {"job": job})


@pytest.mark.usefixtures("isolated_worker_queue")
def test_sweep_reaches_ready_job_while_document_locked(uow_factory, tmp_path, monkeypatch) -> None:
    factory, worker_engine = uow_factory
    uid, ws_id = _seed_user(factory)
    busy_doc, _ = _seed_doc_and_job(factory, uid, ws_id)
    _, ready_job = _seed_doc_and_job(factory, uid, ws_id, attempts=0)
    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "UPDATE findocs.jobs SET status='queued', lease_token=NULL, lease_until=NULL, "
                "locked_by=NULL, run_after='1900-01-01' WHERE id=:id"
            ),
            {"id": ready_job},
        )
        uow.commit()

    worker = Worker(factory, LocalBlobStorage(tmp_path))
    claimed = []
    sweeps = []
    sweep = worker.sweep

    def checked_sweep(timeout):
        sweep(timeout)
        sweeps.append(True)

    def claim_ready():
        with factory.begin_service() as uow:
            lease = uow.jobs.claim(worker.id, frozenset({"process_document"}))
        claimed.append(lease.job_id if lease else None)
        return True

    monkeypatch.setattr(worker, "run_one", claim_ready)
    monkeypatch.setattr(worker, "sweep", checked_sweep)
    with worker_engine.begin() as locker:
        locker.execute(
            text("SELECT id FROM findocs.documents WHERE id=:id FOR UPDATE"), {"id": busy_doc}
        )
        run_iteration(worker, 30, 0)
        assert sweeps == [True]
        assert claimed == [ready_job]


@pytest.mark.usefixtures("isolated_worker_queue")
def test_mark_failed_with_cancel_requested_transitions_to_cancelled(uow_factory) -> None:
    factory, worker_eng = uow_factory
    uid, ws_id = _seed_user(factory)
    doc_id, job_id = _seed_doc_and_job(factory, uid, ws_id, attempts=0, max_attempts=3)
    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "UPDATE findocs.jobs SET status = 'queued', lease_token = NULL, "
                "lease_until = NULL, locked_by = NULL WHERE document_id = :d"
            ),
            {"d": doc_id},
        )
        uow.commit()

    jobs_repo = PgJobRepository(None, worker_engine=worker_eng)  # type: ignore[arg-type]
    lease = jobs_repo.claim("w1", frozenset({"process_document"}))
    assert lease is not None and lease.job_id == job_id

    with factory.begin_service() as uow:
        uow.conn.execute(
            text("UPDATE findocs.jobs SET cancel_requested = true WHERE id = :id"),
            {"id": lease.job_id},
        )
        uow.commit()

    with factory.begin_service() as uow:
        PgProcessingRepository(uow.conn).mark_failed(uow, lease, "transient_err", retryable=True)
        uow.commit()

    with factory.begin_service() as uow:
        row = uow.conn.execute(
            text(
                "SELECT status, lease_token, lease_until, locked_by, finished_at "
                "FROM findocs.jobs WHERE id = :id"
            ),
            {"id": lease.job_id},
        ).one()
    assert row.status == "cancelled"
    assert row.lease_token is None
    assert row.lease_until is None
    assert row.locked_by is None
    assert row.finished_at is not None


def test_complete_generation_vs_delete_chat_no_deadlock(uow_factory) -> None:
    factory, _ = uow_factory
    uid, ws_id = _seed_user(factory)
    ctx = AccessContext(user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active")

    with factory.begin(user_id=uid) as uow:
        chats = PgChatRepository(uow.conn)
        chat = chats.create_chat(uow, ctx, chat_id=uuid4(), title="Race Chat")
        ticket = chats.begin_generation(
            uow, ctx, chat.id, uuid4(), "Q?", WorkspaceScope(), False, b"\x01" * 32
        )
        uow.commit()

    out = GenerationOutput(
        answer_status="answered", content="Answer", context=(), sources=(), meta={}
    )

    def _complete() -> CompleteOutcome:
        with factory.begin(user_id=uid) as uow:
            res = PgChatRepository(uow.conn).complete_generation(uow, ctx, ticket, out)
            uow.commit()
            return res

    def _delete() -> None:
        with factory.begin(user_id=uid) as uow:
            PgChatRepository(uow.conn).delete_chat(uow, ctx, chat.id)
            uow.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_complete)
        f2 = pool.submit(_delete)
        outcome = f1.result(timeout=10)
        f2.result(timeout=10)

    assert outcome in (CompleteOutcome.STORED, CompleteOutcome.STALE)


def test_rls_cm_update_archived_workspace_and_archiving_during_generation(uow_factory) -> None:
    factory, _ = uow_factory
    uid, _ = _seed_user(factory)
    ws_id = uuid4()
    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspaces (id, name, kind, personal_owner_id, created_by) "
                "VALUES (:ws, 'SharedArch', 'shared', NULL, :uid)"
            ),
            {"ws": ws_id, "uid": uid},
        )
        uow.conn.execute(
            text("INSERT INTO findocs.workspace_usage (workspace_id) VALUES (:ws)"),
            {"ws": ws_id},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role, added_by) "
                "VALUES (:ws, :uid, 'owner', :uid)"
            ),
            {"ws": ws_id, "uid": uid},
        )
        uow.commit()
    ctx = AccessContext(user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active")

    with factory.begin(user_id=uid) as uow:
        chats = PgChatRepository(uow.conn)
        chat = chats.create_chat(uow, ctx, chat_id=uuid4(), title="Arch Chat")
        ticket = chats.begin_generation(
            uow, ctx, chat.id, uuid4(), "Q?", WorkspaceScope(), False, b"\x02" * 32
        )
        uow.commit()

    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "UPDATE findocs.workspaces SET status = 'archived', archived_at = now() "
                "WHERE id = :ws"
            ),
            {"ws": ws_id},
        )
        uow.commit()

    out = GenerationOutput(
        answer_status="answered", content="Answer", context=(), sources=(), meta={}
    )
    with factory.begin(user_id=uid) as uow:
        outcome = PgChatRepository(uow.conn).complete_generation(uow, ctx, ticket, out)
        uow.commit()
    assert outcome == CompleteOutcome.STALE

    with factory.begin(user_id=uid) as uow:
        assert PgChatRepository(uow.conn).get_chat(uow, ctx, chat.id).id == chat.id

    with factory.begin_service() as uow:
        fail_res = PgChatRepository(uow.conn).fail_generation(
            uow, ctx, ticket, "workspace_archived"
        )
        uow.commit()
    assert fail_res == CompleteOutcome.STORED

    with factory.begin(user_id=uid) as uow:
        PgChatRepository(uow.conn).delete_chat(uow, ctx, chat.id)
        uow.commit()


def test_chat_deletion_journal_trigger_direct_member_and_rollback(uow_factory) -> None:
    factory, _ = uow_factory
    u1, _ = _seed_user(factory)
    u2, _ = _seed_user(factory)
    shared_ws = uuid4()
    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspaces (id, name, kind, personal_owner_id, created_by) "
                "VALUES (:ws, 'Shared', 'shared', NULL, :u1)"
            ),
            {"ws": shared_ws, "u1": u1},
        )
        uow.conn.execute(
            text("INSERT INTO findocs.workspace_usage (workspace_id) VALUES (:ws)"),
            {"ws": shared_ws},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role, added_by) "
                "VALUES (:ws, :u1, 'owner', :u1)"
            ),
            {"ws": shared_ws, "u1": u1},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role, added_by) "
                "VALUES (:ws, :u2, 'editor', :u1)"
            ),
            {"ws": shared_ws, "u2": u2, "u1": u1},
        )
        uow.commit()

    ctx1 = AccessContext(
        user_id=u1, workspace_id=shared_ws, role="owner", workspace_status="active"
    )
    ctx2 = AccessContext(
        user_id=u2, workspace_id=shared_ws, role="editor", workspace_status="active"
    )

    with factory.begin(user_id=u1) as uow:
        c1 = PgChatRepository(uow.conn).create_chat(uow, ctx1, chat_id=uuid4(), title="Direct")
        c_rb = PgChatRepository(uow.conn).create_chat(uow, ctx1, chat_id=uuid4(), title="Rollback")
        uow.commit()

    with factory.begin(user_id=u2) as uow:
        c2a = PgChatRepository(uow.conn).create_chat(uow, ctx2, chat_id=uuid4(), title="M1")
        c2b = PgChatRepository(uow.conn).create_chat(uow, ctx2, chat_id=uuid4(), title="M2")
        uow.commit()

    with factory.begin(user_id=u1) as uow:
        PgChatRepository(uow.conn).delete_chat(uow, ctx1, c_rb.id)
        uow.rollback()

    with factory.begin_service() as uow:
        rb_cnt = uow.conn.execute(
            text("SELECT count(*) FROM findocs.deletion_journal WHERE entity_id = :id"),
            {"id": c_rb.id},
        ).scalar_one()
        assert rb_cnt == 0

    with factory.begin(user_id=u1) as uow:
        PgChatRepository(uow.conn).delete_chat(uow, ctx1, c1.id)
        uow.commit()

    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "DELETE FROM findocs.workspace_members WHERE workspace_id = :ws AND user_id = :u2"
            ),
            {"ws": shared_ws, "u2": u2},
        )
        uow.commit()

    with factory.begin_service() as uow:
        rows = uow.conn.execute(
            text(
                "SELECT entity_id, action FROM findocs.deletion_journal WHERE entity_id = ANY(:ids)"
            ),
            {"ids": [c1.id, c2a.id, c2b.id]},
        ).all()
    assert len(rows) == 3
    assert all(r.action == "deleted" for r in rows)


def test_mark_failed_vs_soft_delete_no_deadlock(uow_factory) -> None:
    factory, _ = uow_factory
    uid, ws_id = _seed_user(factory)
    doc_id, job_id = _seed_doc_and_job(factory, uid, ws_id, attempts=1, max_attempts=3)
    with factory.begin_service() as uow:
        row = uow.conn.execute(
            text("""
                UPDATE findocs.jobs SET lease_until = now() + interval '1 minute'
                WHERE id = :job_id RETURNING lease_token, lease_until
            """),
            {"job_id": job_id},
        ).one()
        uow.commit()
    lease = JobLease(
        job_id, "process_document", row.lease_token, 1, 3, row.lease_until, ws_id, doc_id, {}
    )
    ctx = AccessContext(user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active")

    def _fail() -> str:
        try:
            with factory.begin_service() as uow:
                PgProcessingRepository(uow.conn).mark_failed(uow, lease, "err", retryable=True)
                uow.commit()
            return "ok"
        except LeaseLost:
            return "lease_lost"

    def _delete() -> None:
        with factory.begin(user_id=uid) as uow:
            PgDocumentRepository(uow.conn).soft_delete(ctx, doc_id)
            uow.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_fail)
        f2 = pool.submit(_delete)
        res = f1.result(timeout=10)
        f2.result(timeout=10)

    assert res in ("ok", "lease_lost")
    with factory.begin_service() as uow:
        doc = uow.conn.execute(
            text("SELECT deleted_at FROM findocs.documents WHERE id = :id"),
            {"id": doc_id},
        ).one()
        job = uow.conn.execute(
            text("SELECT status FROM findocs.jobs WHERE id = :id"),
            {"id": lease.job_id},
        ).one()
    assert doc.deleted_at is not None
    assert job.status == "cancelled"


def _claim_specific_purge(factory, job_id, workspace):
    token = uuid4()
    until = datetime.now(UTC) + timedelta(minutes=5)
    with factory.begin_service() as uow:
        uow.conn.execute(
            text(
                "UPDATE findocs.jobs SET status='running', lease_token=:token, "
                "lease_until=:until, attempts=1 WHERE id=:id AND status='queued'"
            ),
            {"token": token, "until": until, "id": job_id},
        )
        uow.commit()
    return JobLease(job_id, "purge_workspace", token, 1, 5, until, workspace, None, {"version": 2})


def test_failed_workspace_purge_is_requeued_and_cancels_jobs(uow_factory, tmp_path):
    factory, engine = uow_factory
    uid, _ = _seed_user(factory)
    ws = uuid4()
    with factory.begin(uid) as uow:
        uow.workspaces.create_shared(workspace_id=ws, owner_id=uid, name="purge-test")
        uow.commit()
    doc, running = _seed_doc_and_job(factory, uid, ws, attempts=1)
    queued = uuid4()
    failed = uuid4()
    token = uuid4()
    until = datetime.now(UTC) + timedelta(minutes=5)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE findocs.jobs SET lease_token=:token, lease_until=:until WHERE id=:job"),
            {"token": token, "until": until, "job": running},
        )
        conn.execute(
            text(
                "UPDATE findocs.workspaces SET status='pending_deletion', "
                "delete_after=now()-interval '1 minute', version=2 WHERE id=:ws"
            ),
            {"ws": ws},
        )
        conn.execute(
            text(
                "INSERT INTO findocs.jobs (id,kind,dedup_key,workspace_id,document_id,status) "
                "VALUES (:id,'process_document',:dedup,:ws,:doc,'queued')"
            ),
            {"id": queued, "dedup": f"queued:{queued}", "ws": ws, "doc": doc},
        )
        conn.execute(
            text(
                "INSERT INTO findocs.jobs (id,kind,dedup_key,workspace_id,payload,status,"
                "attempts,max_attempts,finished_at) VALUES (:id,'purge_workspace',:dedup,"
                ":ws,jsonb_build_object('version', 2),'failed',5,5,now())"
            ),
            {"id": failed, "dedup": f"purge_ws:{ws}:2", "ws": ws},
        )
    worker = Worker(factory, LocalBlobStorage(tmp_path))
    worker.recover_workspace_purges()
    with engine.begin() as conn:
        assert (
            conn.execute(
                text(
                    "SELECT count(*) FROM findocs.jobs WHERE workspace_id=:ws "
                    "AND kind='purge_workspace' AND status='queued'"
                ),
                {"ws": ws},
            ).scalar_one()
            == 0
        )
        conn.execute(
            text("UPDATE findocs.jobs SET finished_at=now()-interval '9 minutes' WHERE id=:id"),
            {"id": failed},
        )
    worker.recover_workspace_purges()
    worker.recover_workspace_purges()
    with engine.connect() as conn:
        pending = conn.execute(
            text(
                "SELECT id,max_attempts FROM findocs.jobs WHERE workspace_id=:ws "
                "AND kind='purge_workspace' AND status='queued'"
            ),
            {"ws": ws},
        ).all()
    assert len(pending) == 1 and pending[0].max_attempts == 5
    lease = _claim_specific_purge(factory, pending[0].id, ws)
    worker.purge_workspace(lease)
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT id FROM findocs.workspaces WHERE id=:ws"), {"ws": ws}).first()
            is None
        )
        rows = dict(
            conn.execute(
                text("SELECT id,status FROM findocs.jobs WHERE id IN (:q,:r)"),
                {"q": queued, "r": running},
            ).all()
        )
        assert rows[queued] == "cancelled" and rows[running] == "running"
        assert conn.execute(
            text("SELECT cancel_requested FROM findocs.jobs WHERE id=:id"), {"id": running}
        ).scalar_one()

    from types import SimpleNamespace

    from app.domain.blobs import BlobKey

    run_id = uuid4()
    stale_result = SimpleNamespace(
        run_id=run_id,
        result=SimpleNamespace(document_id=doc),
        extracted_text_blob=SimpleNamespace(key=BlobKey(ws, doc, "extracted_text", run_id)),
    )
    old_lease = JobLease(running, "process_document", token, 1, 3, until, ws, doc, {})
    with pytest.raises(LeaseLost), factory.begin_service() as uow:
        uow.processing.publish_run(uow, old_lease, stale_result)


def test_publish_and_workspace_purge_share_lock_order(uow_factory, tmp_path):
    from threading import Event

    from sqlalchemy import event

    from app.domain.blobs import BlobKey
    from app.domain.documents import ProcessingRunResult
    from app.domain.processing import Anchor, ExtractedBlock, ExtractedChunk, ProcessingResult

    factory, engine = uow_factory
    uid, _ = _seed_user(factory)
    ws = uuid4()
    with factory.begin(uid) as uow:
        uow.workspaces.create_shared(workspace_id=ws, owner_id=uid, name="purge race")
        uow.commit()
    doc, job = _seed_doc_and_job(factory, uid, ws, attempts=1)
    until = datetime.now(UTC) + timedelta(minutes=5)
    run = uuid4()
    storage = LocalBlobStorage(tmp_path)
    key = BlobKey(ws, doc, "extracted_text", run)
    with storage.open_writer(key, 1024) as writer:
        writer.write(b"example")
        blob = writer.finish()
    with factory.begin_service() as uow:
        uow.blobs.reserve(uow, key, ws, timedelta(hours=1))
        token = uow.conn.execute(
            text("UPDATE findocs.jobs SET lease_until=:until WHERE id=:job RETURNING lease_token"),
            {"until": until, "job": job},
        ).scalar_one()
        uow.conn.execute(
            text(
                "UPDATE findocs.workspaces SET status='pending_deletion', "
                "delete_after=now()-interval '1 minute', version=2 WHERE id=:ws"
            ),
            {"ws": ws},
        )
        purge_id = uow.jobs.enqueue(
            uow,
            "purge_workspace",
            f"purge_ws:{ws}:2",
            workspace_id=ws,
            document_id=None,
            payload={"version": 2},
        )
        uow.commit()
    result = ProcessingResult(
        document_id=doc,
        format="txt",
        extracted_text="example",
        blocks=(ExtractedBlock(0, "text", "example", 0, 7, Anchor("txt")),),
        chunks=(ExtractedChunk(0, 0, "example", 0, 7, 1),),
        page_count=None,
        warnings=(),
        parser_name="test",
        parser_version="1",
        pipeline_version=2,
        tokenizer_sha256="0" * 64,
        chunk_size=350,
        chunk_overlap=50,
    )
    lease = JobLease(job, "process_document", token, 1, 3, until, ws, doc, {})
    payload = ProcessingRunResult(run, result, blob, {}, {})
    purge_lease = _claim_specific_purge(factory, purge_id, ws)
    doc_locked, purge_waiting = Event(), Event()

    def observe(_conn, _cursor, statement, _params, _ctx, _many):
        if (
            "findocs.documents WHERE workspace_id" in statement
            and "ORDER BY id FOR UPDATE" in statement
        ):
            purge_waiting.set()

    def publish():
        with factory.begin_service() as uow:
            uow.conn.execute(
                text("SELECT id FROM findocs.documents WHERE id=:id FOR UPDATE"), {"id": doc}
            )
            doc_locked.set()
            assert purge_waiting.wait(5)
            uow.processing.publish_run(uow, lease, payload)
            uow.commit()

    def purge():
        assert doc_locked.wait(5)
        Worker(factory, storage).purge_workspace(purge_lease)

    event.listen(engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(publish), pool.submit(purge)]
            for task in tasks:
                task.result(timeout=10)
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT id FROM findocs.workspaces WHERE id=:id"), {"id": ws}).first()
            is None
        )


def test_concurrent_document_purge_recovery_is_idempotent(uow_factory, tmp_path):
    from threading import Barrier

    factory, engine = uow_factory
    user, workspace = _seed_user(factory)
    document, _ = _seed_doc_and_job(factory, user, workspace, attempts=1)
    ctx = AccessContext(user, workspace, "owner", "active")
    with factory.begin(user) as uow:
        uow.documents.soft_delete(ctx, document)
        uow.commit()
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE findocs.jobs SET status='failed', attempts=5, "
                "finished_at=now()-interval '9 minutes' "
                "WHERE document_id=:doc AND kind='purge_document'"
            ),
            {"doc": document},
        )
    barrier = Barrier(2)

    def recover():
        barrier.wait(timeout=5)
        Worker(factory, LocalBlobStorage(tmp_path)).recover_document_purges()

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(recover) for _ in range(2)]
        for task in tasks:
            task.result(timeout=10)
    with engine.connect() as conn:
        jobs = conn.execute(
            text(
                "SELECT max_attempts FROM findocs.jobs WHERE document_id=:doc "
                "AND kind='purge_document' AND status='queued'"
            ),
            {"doc": document},
        ).all()
    assert len(jobs) == 1 and jobs[0].max_attempts == 5
