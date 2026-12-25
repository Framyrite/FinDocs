"""Race a real publisher against registry transitions on another connection."""

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
import test_a8_embeddings as helpers
from sqlalchemy import text
from test_a8_embeddings import MODEL, V, _fill_and_activate, _publish_txt

from app.domain.common import AccessContext
from app.domain.documents import PublishOutcome
from app.domain.exceptions import LeaseLost
from app.repositories.blobs import LocalBlobStorage
from app.repositories.processing import PgProcessingRepository

pytestmark = pytest.mark.skipif(
    os.getenv("FINDOCS_A8_DISPOSABLE") != "1", reason="requires disposable A8 DB"
)
uow_factory = helpers.uow_factory


@pytest.fixture
def owner(uow_factory):
    uid, ws = uuid4(), uuid4()
    with uow_factory.begin() as u:
        u.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws,
            email=f"{uid}@findocs.example",
            password_hash="test",
            recovery_code_hash=hashlib.sha256(uid.bytes).digest(),
            display_name="Publisher",
        )
        u.commit()
    return AccessContext(uid, ws, "owner", "active")


def test_registry_waits_for_publication(uow_factory, owner, tmp_path, monkeypatch):
    storage = LocalBlobStorage(tmp_path)
    doc = uuid4()
    with uow_factory.begin_service() as u:
        u.embeddings.register(MODEL)
        u.embeddings.register(replace(MODEL, model_id=2, digest="c" * 64))
        u.commit()
    publish = PgProcessingRepository.publish_run

    def race(action, model, previous, vectors):
        waiting = Queue()

        def transition():
            with uow_factory.begin_service() as other:
                other.conn.execute(text("SET LOCAL lock_timeout='10s'"))
                # The incomplete publication must not be visible on this connection.
                assert (
                    other.conn.scalar(
                        text("SELECT active_run_id FROM findocs.documents WHERE id=:doc"),
                        {"doc": doc},
                    )
                    == previous
                )
                waiting.put(other.conn.scalar(text("SELECT pg_backend_pid()")))
                getattr(other.embeddings, action)(model)
                other.commit()

        with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:

            def publish_while_transitioning(repo, uow, lease, run, **kwargs):
                outcome = publish(repo, uow, lease, run, **kwargs)
                assert outcome == PublishOutcome.PUBLISHED
                nonlocal task
                task = pool.submit(transition)
                pid = waiting.get(timeout=5)
                deadline = monotonic() + 5
                while not uow.conn.scalar(
                    text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid}
                ):
                    if task.done():
                        task.result()
                        pytest.fail("transition bypassed the uncommitted publisher")
                    assert monotonic() < deadline, "transition did not wait for publisher"
                    sleep(0.01)
                return outcome

            task = None
            patch.setattr(PgProcessingRepository, "publish_run", publish_while_transitioning)
            run = _publish_txt(
                uow_factory,
                storage,
                owner,
                doc,
                "race.txt",
                "Text",
                previous_run_id=previous,
                vectors=vectors,
            )
            task.result(timeout=10)
            return run

    first = race("start_build", 1, None, None)
    with uow_factory.begin_service() as u:
        assert u.embeddings.missing_count(1) == 1
        assert (
            u.conn.scalar(
                text(
                    "SELECT count(*) FROM findocs.jobs WHERE kind='embed_backfill' "
                    "AND payload->>'run_id'=:run AND status='queued'"
                ),
                {"run": str(first)},
            )
            == 1
        )
    _fill_and_activate(uow_factory, 1)
    with uow_factory.begin_service() as u:
        u.embeddings.start_build(2)
        u.commit()
    second = race("activate", 2, first, {1: [V], 2: [V]})
    with uow_factory.begin_service() as u:
        assert u.embeddings.profiles().active.model_id == 2
        assert u.embeddings.missing_count(2) == 0
        assert (
            u.conn.scalar(
                text(
                    "SELECT count(DISTINCT model_id) FROM findocs.chunk_embeddings "
                    "WHERE run_id=:run"
                ),
                {"run": second},
            )
            == 2
        )


@pytest.mark.parametrize("reason", ["lost_lease", "deleted"])
def test_publication_interrupted_after_inference(uow_factory, owner, tmp_path, monkeypatch, reason):
    doc = uuid4()
    publish = PgProcessingRepository.publish_run
    with uow_factory.begin_service() as u:
        active = u.embeddings.profiles().active

    def interrupted(repo, uow, lease, run, **kwargs):
        # Inference has finished. Commit the concurrent change before publication locks.
        with uow_factory.begin_service() as other:
            if reason == "lost_lease":
                other.conn.execute(
                    text("UPDATE findocs.jobs SET lease_token=:token WHERE id=:job"),
                    {"token": uuid4(), "job": lease.job_id},
                )
            else:
                other.documents.soft_delete(owner, doc)
            other.commit()
        return publish(repo, uow, lease, run, **kwargs)

    monkeypatch.setattr(PgProcessingRepository, "publish_run", interrupted)

    def attempt():
        return _publish_txt(
            uow_factory,
            LocalBlobStorage(tmp_path),
            owner,
            doc,
            "cancel.txt",
            "Data",
            vectors={active.model_id: [V]} if active else None,
        )

    if reason == "lost_lease":
        with pytest.raises(LeaseLost):
            attempt()
    else:
        attempt()
    with uow_factory.begin_service() as u:
        row = u.conn.execute(
            text("SELECT active_run_id,deleted_at FROM findocs.documents WHERE id=:doc"),
            {"doc": doc},
        ).one()
        assert row.active_run_id is None
        assert (row.deleted_at is not None) == (reason == "deleted")
        for table in ("processing_runs", "chunks", "chunk_embeddings"):
            assert (
                u.conn.scalar(
                    text(f"SELECT count(*) FROM findocs.{table} WHERE document_id=:doc"),
                    {"doc": doc},
                )
                == 0
            )
