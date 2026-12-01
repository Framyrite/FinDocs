"""Run the PostgreSQL-backed Alpha processing queue."""

import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from pydantic import TypeAdapter
from sqlalchemy import text

from app.core.alpha_config import AlphaSettings
from app.domain.blobs import BlobKey
from app.domain.documents import ProcessingRunResult
from app.domain.exceptions import LeaseLost
from app.domain.processing import ProcessingResult
from app.processing import (
    ContentTooLargeError,
    EmptyDocumentError,
    InvalidTxtEncodingError,
)
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.gc import BlobGarbageCollector
from app.repositories.retention import PgRetentionRepository
from app.repositories.uow import UnitOfWorkFactory

logger = logging.getLogger(__name__)
APP_ROOT = Path(__file__).resolve().parents[1]


def parse_txt(data, document_id):
    # The child receives the document bytes and the tokenizer path only.
    env = {
        "PYTHONPATH": os.pathsep.join(
            [str(APP_ROOT), *(str(Path(path).resolve()) for path in sys.path if path)]
        )
    }
    if tokenizer_dir := os.environ.get("FINDOCS_TOKENIZER_DIR"):
        env["FINDOCS_TOKENIZER_DIR"] = str(Path(tokenizer_dir).resolve())
    with (
        tempfile.TemporaryDirectory(prefix="findocs-parse-") as directory,
        tempfile.TemporaryFile(dir=directory) as output,
    ):
        result = subprocess.run(
            [
                sys.executable,
                str(APP_ROOT / "app" / "processing" / "isolated_txt.py"),
                str(document_id),
            ],
            cwd=directory,
            env=env,
            input=data,
            stdout=output,
            stderr=subprocess.DEVNULL,
            timeout=45,
            check=False,
        )
        if result.returncode < 0:
            raise TimeoutError("TXT parser exceeded its limits.")
        if result.returncode or output.tell() > 64 * 1024 * 1024:
            raise RuntimeError("TXT parser failed.")
        output.seek(0)
        data = json.load(output)
    if "error" in data:
        errors = {
            kind.__name__: kind
            for kind in (InvalidTxtEncodingError, EmptyDocumentError, ContentTooLargeError)
        }
        raise errors[data["error"]]
    outcome = TypeAdapter(ProcessingResult).validate_python(data["result"])
    outcome.validate()
    return outcome


class Worker:
    def __init__(self, factory, storage):
        self.factory = factory
        self.storage = storage
        self.id = f"{socket.gethostname()}:{uuid4()}"

    def run_one(self) -> bool:
        with self.factory.begin_service() as uow:
            lease = uow.jobs.claim(self.id, frozenset({"process_document", "purge_document"}))
        if lease is None:
            return False
        if lease.kind == "purge_document":
            try:
                self.purge(lease)
            except Exception:
                logger.warning("Purge failed for job %s", lease.job_id)
                self.mark_failed(lease, "purge_failed", retryable=True)
            return True

        stopped, lost = Event(), Event()

        def renew():
            while not stopped.wait(60):
                try:
                    with self.factory.begin_service() as uow:
                        if uow.jobs.heartbeat(lease):
                            continue
                except Exception:
                    logger.error("Worker heartbeat failed for job %s", lease.job_id)
                lost.set()
                return

        heartbeat = Thread(target=renew, daemon=True)
        heartbeat.start()
        try:
            self.process(lease, lost)
        except LeaseLost:
            logger.info("Worker lease lost for job %s", lease.job_id)
        except Exception as exc:
            code = next(
                (
                    name
                    for kind, name in (
                        (InvalidTxtEncodingError, "txt_encoding"),
                        (EmptyDocumentError, "empty_document"),
                        (ContentTooLargeError, "content_too_large"),
                        ((TimeoutError, subprocess.TimeoutExpired), "processing_timeout"),
                    )
                    if isinstance(exc, kind)
                ),
                "processing_failed",
            )
            if not lost.is_set():
                self.mark_failed(
                    lease,
                    code,
                    retryable=code == "processing_failed"
                    or (code == "processing_timeout" and lease.attempt < 2),
                )
        finally:
            stopped.set()
            heartbeat.join()
        return True

    def mark_failed(self, lease, code, *, retryable):
        try:
            with self.factory.begin_service() as uow:
                uow.processing.mark_failed(uow, lease, code, retryable)
                uow.commit()
        except LeaseLost:
            logger.info("Worker lease lost for job %s", lease.job_id)

    def process(self, lease, lost):
        run_id = uuid4()
        original = BlobKey(lease.workspace_id, lease.document_id, "original")
        extracted = BlobKey(lease.workspace_id, lease.document_id, "extracted_text", run_id)
        with self.factory.begin_service() as uow:
            uow.conn.execute(
                text("""
                UPDATE findocs.documents SET status='processing',
                    updated_at=now(), version=version+1
                WHERE id=:doc AND status='uploaded' AND deleted_at IS NULL
                AND EXISTS (SELECT 1 FROM findocs.jobs WHERE id=:job AND lease_token=:token
                            AND status='running' AND lease_until>now())
                """),
                {"doc": lease.document_id, "job": lease.job_id, "token": lease.lease_token},
            )
            uow.blobs.reserve(uow, extracted, lease.workspace_id, timedelta(hours=1))
            uow.commit()
        started = time.monotonic()
        with self.storage.open(original) as file:
            data = file.read(10 * 1024 * 1024 + 1)
        if len(data) > 10 * 1024 * 1024:
            raise ContentTooLargeError
        result = parse_txt(data, lease.document_id)
        encoded = result.extracted_text.encode()
        with self.storage.open_writer(extracted, 10 * 1024 * 1024) as writer:
            writer.write(encoded)
            blob = writer.finish()
        if lost.is_set():
            return
        stats = {
            "duration_ms": round(1000 * (time.monotonic() - started)),
            "blocks": len(result.blocks),
            "chunks": len(result.chunks),
            "chars": len(result.extracted_text),
            "pages": 0,
        }
        with self.factory.begin_service() as uow:
            uow.processing.publish_run(
                uow, lease, ProcessingRunResult(run_id, result, blob, {}, stats)
            )
            uow.commit()

    def purge(self, lease):
        params = {"doc": lease.document_id, "job": lease.job_id, "lease": lease.lease_token}
        with self.factory.begin_service() as uow:
            row = uow.conn.execute(
                text("""
                SELECT deleted_at FROM findocs.documents WHERE id=:doc FOR UPDATE
                """),
                params,
            ).one_or_none()
            locked = uow.conn.execute(
                text("""
                SELECT id FROM findocs.jobs WHERE id=:job AND lease_token=:lease
                    AND status='running' AND lease_until>now() FOR UPDATE
                """),
                params,
            ).one_or_none()
            if locked is None:
                return
            if row is not None and row.deleted_at is None:
                raise RuntimeError("Purge requested for an active document")
            if row is not None:
                uow.conn.execute(
                    text("""
                    UPDATE findocs.chat_messages SET content='', content_redacted_at=now()
                    WHERE id IN (SELECT message_id FROM findocs.message_context_documents
                                 WHERE document_id=:doc)
                    """),
                    params,
                )
                uow.conn.execute(
                    text("""
                    UPDATE findocs.message_sources SET quote='', redacted_at=now()
                    WHERE message_id IN (SELECT message_id FROM findocs.message_context_documents
                                         WHERE document_id=:doc)
                    """),
                    params,
                )
                uow.conn.execute(
                    text("""
                    UPDATE findocs.blob_objects SET state='deleting',
                        not_before=now() + interval '24 hours', updated_at=now()
                    WHERE storage_key IN (
                        SELECT storage_key FROM findocs.documents WHERE id=:doc
                        UNION ALL
                        SELECT extracted_text_key FROM findocs.processing_runs
                        WHERE document_id=:doc
                    )
                    """),
                    params,
                )
                uow.conn.execute(text("DELETE FROM findocs.documents WHERE id=:doc"), params)
            uow.conn.execute(
                text("""
                UPDATE findocs.jobs SET status='succeeded', lease_token=NULL, lease_until=NULL,
                    locked_by=NULL, finished_at=now(), updated_at=now() WHERE id=:job
                """),
                params,
            )
            uow.commit()

    def sweep(self, timeout_seconds):
        with self.factory.begin_service() as uow:
            # The reaper opens its own transaction, so its timeout must be set there.
            uow.jobs.reap_expired(statement_timeout_ms=2000)
            uow.conn.execute(text("SET LOCAL statement_timeout = '2s'"))
            PgRetentionRepository(uow.conn).cleanup_batch()
            # Serialize with begin/retry/completion in the same chat-first order.
            chat_ids = (
                uow.conn.execute(
                    text("""
                SELECT c.id FROM findocs.chats c
                WHERE EXISTS (
                    SELECT 1 FROM findocs.chat_messages m
                    WHERE m.chat_id=c.id AND m.generation_status='pending'
                      AND m.updated_at < now() - make_interval(secs => :seconds)
                )
                ORDER BY c.id LIMIT 100 FOR UPDATE SKIP LOCKED
                """),
                    {"seconds": timeout_seconds + 60},
                )
                .scalars()
                .all()
            )
            if chat_ids:
                changed = (
                    uow.conn.execute(
                        text("""
                    UPDATE findocs.chat_messages SET generation_status='failed',
                        generation_attempt=NULL,
                        error_code='generation_interrupted', updated_at=now()
                    WHERE chat_id = ANY(:chat_ids) AND generation_status='pending'
                        AND updated_at < now() - make_interval(secs => :seconds)
                    RETURNING chat_id
                    """),
                        {"seconds": timeout_seconds + 60, "chat_ids": chat_ids},
                    )
                    .scalars()
                    .all()
                )
                if changed:
                    uow.conn.execute(
                        text("""
                        UPDATE findocs.chats SET updated_at=now(), version=version+1
                        WHERE id = ANY(:chat_ids)
                        """),
                        {"chat_ids": list(set(changed))},
                    )
            uow.commit()
        BlobGarbageCollector().cleanup_batch(self.factory, self.storage, statement_timeout_ms=2000)


def run_iteration(worker, timeout_seconds, next_sweep):
    if time.monotonic() >= next_sweep:
        # A failed maintenance pass must not starve the processing queue.
        next_sweep = time.monotonic() + 60
        try:
            worker.sweep(timeout_seconds)
        except Exception as exc:
            logger.error("Worker sweep failed: %s", type(exc).__name__)
    try:
        if not worker.run_one():
            time.sleep(0.5)
    except Exception as exc:
        logger.error("Worker iteration failed: %s", type(exc).__name__)
        time.sleep(2)
    return next_sweep


def main():
    logging.basicConfig(level=logging.INFO)
    config = AlphaSettings()
    if config.worker_database_url is None:
        raise SystemExit("Требуется FINDOCS_WORKER_DATABASE_URL.")
    engine = create_db_engine(config.worker_database_url.get_secret_value())
    worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(config.blob_dir))
    next_sweep = 0.0
    while True:
        try:
            next_sweep = run_iteration(worker, config.llm_timeout_seconds, next_sweep)
        except Exception as exc:
            logger.error("Worker iteration failed: %s", type(exc).__name__)
            time.sleep(2)


if __name__ == "__main__":
    main()
