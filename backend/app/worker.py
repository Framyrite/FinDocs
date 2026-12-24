"""Run the PostgreSQL-backed Alpha processing queue."""

import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app import metrics
from app.core.alpha_config import AlphaSettings
from app.domain.blobs import BlobKey
from app.domain.documents import ProcessingRunResult
from app.domain.exceptions import LeaseLost, NotFound
from app.domain.gamma_contracts import EmbeddingError, PublishGuard, RegistryChanged
from app.domain.processing import ProcessingResult
from app.legacy import database_owner
from app.processing import (
    ContentTooLargeError,
    EmptyDocumentError,
    InvalidTxtContentError,
    InvalidTxtEncodingError,
)
from app.processing.isolated_txt import MEMORY_LIMIT_EXIT_CODE
from app.processing.office import OfficeDocumentError
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.gc import BlobGarbageCollector
from app.repositories.retention import PgRetentionRepository
from app.repositories.uow import UnitOfWorkFactory
from app.retrieval.providers import Providers

logger = logging.getLogger(__name__)
APP_ROOT = Path(__file__).resolve().parents[1]


def lock_timed_out(error):
    # Repositories may wrap the driver's exception in a storage error.
    while error is not None:
        if getattr(getattr(error, "orig", None), "sqlstate", None) == "55P03":
            return True
        error = error.__cause__
    return False


def require_lease(lost):
    if lost.is_set():
        raise LeaseLost("lease_lost")


def parse_txt(data, document_id, lost, *, fmt="txt"):
    # The child receives the document bytes and the tokenizer path only.
    env = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": os.pathsep.join(
            [str(APP_ROOT), *(str(Path(path).resolve()) for path in sys.path if path)]
        ),
    }
    if sys.platform == "win32" and (system_root := os.environ.get("SYSTEMROOT")):
        env["SYSTEMROOT"] = system_root
    if tokenizer_dir := os.environ.get("FINDOCS_TOKENIZER_DIR"):
        env["FINDOCS_TOKENIZER_DIR"] = str(Path(tokenizer_dir).resolve())
    with (
        tempfile.TemporaryDirectory(prefix="findocs-parse-") as directory,
        tempfile.TemporaryFile(dir=directory) as output,
    ):
        with subprocess.Popen(
            [
                sys.executable,
                str(APP_ROOT / "app" / "processing" / "isolated_txt.py"),
                str(document_id),
                fmt,
            ],
            cwd=directory,
            env=env,
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=subprocess.DEVNULL,
        ) as process:
            deadline = time.monotonic() + {"pdf": 180, "docx": 60}.get(fmt, 45)
            try:
                pending_input = data
                while True:
                    require_lease(lost)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("TXT parser exceeded its time limit.")
                    try:
                        process.communicate(pending_input, timeout=min(remaining, 0.25))
                    except subprocess.TimeoutExpired:
                        pending_input = None
                    else:
                        break
            finally:
                if process.poll() is None:
                    process.kill()
            returncode = process.returncode
        require_lease(lost)
        if returncode < 0 or returncode == MEMORY_LIMIT_EXIT_CODE:
            raise TimeoutError("TXT parser exceeded its limits.")
        if returncode or output.tell() > 64 * 1024 * 1024:
            raise RuntimeError(f"TXT parser failed with exit code {returncode}.")
        output.seek(0)
        data = json.load(output)
    if "document_error" in data:
        raise OfficeDocumentError(data["document_error"])
    if "error" in data:
        errors = {
            kind.__name__: kind
            for kind in (
                InvalidTxtEncodingError,
                InvalidTxtContentError,
                EmptyDocumentError,
                ContentTooLargeError,
            )
        }
        raise errors[data["error"]]
    outcome = TypeAdapter(ProcessingResult).validate_python(data["result"])
    outcome.validate()
    return outcome


class Worker:
    def __init__(self, factory, storage, config=None, *, providers=None):
        self.config = config or AlphaSettings()
        self.providers = providers or Providers(self.config)
        self.factory = factory
        self.storage = storage
        self.id = f"{socket.gethostname()}:{uuid4()}"
        self.reaper_cursor = None

    @contextmanager
    def job_transaction(self):
        with self.factory.begin_service() as uow:
            uow.conn.execute(text("SET LOCAL lock_timeout = '2s'"))
            yield uow

    def run_one(self) -> bool:
        with self.factory.begin_service() as uow:
            lease = uow.jobs.claim(
                self.id,
                frozenset(
                    {"process_document", "purge_document", "purge_workspace", "embed_backfill"}
                ),
                statement_timeout_ms=2000,
            )
        if lease is None:
            return False
        if lease.kind in ("purge_document", "purge_workspace"):
            try:
                if lease.kind == "purge_workspace":
                    self.purge_workspace(lease)
                else:
                    self.purge(lease)
            except Exception as exc:
                metrics.event(logger, logging.WARNING, "purge_failed")
                if lock_timed_out(exc):
                    self.defer_after_lock(lease)
                else:
                    self.mark_failed(lease, "purge_failed", retryable=True)
            return True

        stopped, lost = Event(), Event()
        lock_timeout = False

        def renew():
            while not stopped.wait(5):
                try:
                    with self.factory.begin_service() as uow:
                        if uow.jobs.heartbeat(lease, statement_timeout_ms=2000):
                            continue
                except Exception:
                    metrics.event(logger, logging.ERROR, "heartbeat_failed")
                lost.set()
                return

        heartbeat = Thread(target=renew, daemon=True)
        heartbeat.start()
        try:
            if lease.kind == "embed_backfill":
                self.backfill(lease, lost)
            else:
                self.process(lease, lost)
        except LeaseLost:
            metrics.event(logger, logging.INFO, "lease_lost")
        except EmbeddingError as exc:
            metrics.event(logger, logging.ERROR, exc.code)
            if not lost.is_set():
                self.mark_failed(lease, "processing_failed", retryable=exc.retryable)
        except Exception as exc:
            lock_timeout = lock_timed_out(exc)
            code = next(
                (
                    name
                    for kind, name in (
                        (InvalidTxtEncodingError, "txt_encoding"),
                        (InvalidTxtContentError, "document_corrupted"),
                        (EmptyDocumentError, "empty_document"),
                        (ContentTooLargeError, "content_too_large"),
                        ((TimeoutError, subprocess.TimeoutExpired), "processing_timeout"),
                    )
                    if isinstance(exc, kind)
                ),
                "processing_failed",
            )
            if isinstance(exc, OfficeDocumentError):
                code = exc.code
            metrics.event(logger, logging.ERROR, code)
            if not lost.is_set() and not lock_timeout:
                self.mark_failed(
                    lease,
                    code,
                    retryable=code == "processing_failed"
                    or (code == "processing_timeout" and lease.attempt < 2),
                )
        finally:
            stopped.set()
            heartbeat.join(timeout=3)
            if heartbeat.is_alive():
                metrics.event(logger, logging.WARNING, "heartbeat_timeout")
        if lock_timeout:
            self.defer_after_lock(lease)
        return True

    def defer_after_lock(self, lease):
        with self.job_transaction() as uow:
            uow.jobs.defer_after_lock(lease)
            uow.commit()
        metrics.event(logger, logging.INFO, "job_deferred")

    def mark_failed(self, lease, code, *, retryable):
        try:
            with self.job_transaction() as uow:
                uow.processing.mark_failed(uow, lease, code, retryable)
                uow.commit()
            if not retryable or lease.attempt >= lease.max_attempts:
                metrics.failed_job(lease.kind, code)
        except LeaseLost:
            metrics.event(logger, logging.INFO, "lease_lost")

    def process(self, lease, lost):
        require_lease(lost)
        run_id = uuid4()
        original = BlobKey(lease.workspace_id, lease.document_id, "original")
        extracted = BlobKey(lease.workspace_id, lease.document_id, "extracted_text", run_id)
        with self.job_transaction() as uow:
            uow.conn.execute(
                text("""
                UPDATE findocs.documents
                SET status=CASE WHEN status='uploaded' THEN 'processing' ELSE status END,
                    reprocess_state=CASE WHEN status='ready' THEN 'running' END,
                    updated_at=now(), version=version+1
                WHERE id=:doc AND deleted_at IS NULL
                AND (status='uploaded' OR (status='ready' AND reprocess_state='queued'))
                AND EXISTS (SELECT 1 FROM findocs.jobs WHERE id=:job AND lease_token=:token
                            AND status='running' AND lease_until>clock_timestamp()
                            AND NOT cancel_requested)
                """),
                {"doc": lease.document_id, "job": lease.job_id, "token": lease.lease_token},
            )
            require_lease(lost)
            if not uow.jobs.is_active(lease):
                raise LeaseLost("lease_lost")
            registry = uow.embeddings.profiles()
            # The service lease carries the workspace key consumed by documents.get.
            try:
                document = uow.documents.get(lease, lease.document_id)
            except NotFound:
                raise LeaseLost("document_gone") from None
            fmt = document.format
            uow.blobs.reserve(uow, extracted, lease.workspace_id, timedelta(hours=1))
            uow.commit()
        require_lease(lost)
        started = time.monotonic()
        input_limit = {"txt": 10, "pdf": 50, "docx": 20}[fmt] * 1024**2
        with self.storage.open(original) as file:
            data = file.read(input_limit + 1)
        require_lease(lost)
        if len(data) > input_limit:
            raise ContentTooLargeError
        result = parse_txt(data, lease.document_id, lost, fmt=fmt)
        encoded = result.extracted_text.encode()
        require_lease(lost)
        with self.storage.open_writer(extracted, 10 * 1024 * 1024) as writer:
            writer.write(encoded)
            require_lease(lost)
            blob = writer.finish()
        require_lease(lost)
        stats = {
            "duration_ms": round(1000 * (time.monotonic() - started)),
            "blocks": len(result.blocks),
            "chunks": len(result.chunks),
            "chars": len(result.extracted_text),
            "pages": result.page_count or 0,
        }
        cache = {}
        for _ in range(4):
            required = [s for s in (registry.active, registry.building) if s]
            if self.config.embeddings_required and not required:
                raise EmbeddingError("unavailable")
            for spec in required:
                if spec not in cache:
                    provider = self.providers.get(spec)
                    rows = []
                    for start in range(0, len(result.chunks), spec.max_batch):
                        require_lease(lost)
                        batch = result.chunks[start : start + spec.max_batch]
                        rows.extend(provider.embed_documents([c.content for c in batch]))
                    cache[spec] = rows
            require_lease(lost)
            guard = PublishGuard(registry.epoch, document.version, document.active_run_id)
            matrix = {spec.model_id: cache[spec] for spec in required}
            try:
                with self.job_transaction() as uow:
                    uow.processing.publish_run(
                        uow,
                        lease,
                        ProcessingRunResult(run_id, result, blob, matrix, stats),
                        guard=guard if required else None,
                    )
                    uow.commit()
                return
            except RegistryChanged:
                with self.job_transaction() as uow:
                    registry = uow.embeddings.profiles()
        raise RegistryChanged

    def backfill(self, lease, lost):
        mid = int(lease.payload["model_id"])
        rid = UUID(lease.payload["run_id"])
        while True:
            require_lease(lost)
            with self.job_transaction() as uow:
                spec = uow.embeddings.by_id(mid)
                batch = uow.embeddings.missing_chunks(lease, mid, rid, spec.max_batch)
                if not batch:
                    # missing_chunks locks the registry, document and fenced job.
                    if not uow.jobs.is_active(lease):
                        raise LeaseLost("lease_lost")
                    self.finish_locked_job(uow, lease)
                    uow.commit()
                    return
            provider = self.providers.get(spec)
            vectors = provider.embed_documents([chunk.content for chunk in batch])
            rows = dict(zip((c.chunk_id for c in batch), vectors, strict=True))
            require_lease(lost)
            with self.job_transaction() as uow:
                uow.embeddings.write_backfill(lease, mid, rid, rows)
                uow.commit()

    def purge_workspace(self, lease):
        params = {
            "ws": lease.workspace_id,
            "job": lease.job_id,
            "lease": lease.lease_token,
            "version": lease.payload.get("version"),
        }
        with self.job_transaction() as uow:
            current = uow.conn.execute(
                text("""
                    SELECT status, version, delete_after FROM findocs.workspaces
                    WHERE id = :ws FOR NO KEY UPDATE
                """),
                params,
            ).one_or_none()
            # Match publish/soft-delete: lock documents, then jobs, then blobs.
            uow.conn.execute(
                text(
                    "SELECT id FROM findocs.documents WHERE workspace_id = :ws "
                    "ORDER BY id FOR UPDATE"
                ),
                params,
            ).all()
            uow.conn.execute(
                text(
                    "SELECT id FROM findocs.jobs WHERE workspace_id = :ws AND status IN "
                    "('queued', 'running') ORDER BY id FOR UPDATE"
                ),
                params,
            ).all()
            locked = uow.conn.execute(
                text("""
                    SELECT id FROM findocs.jobs WHERE id = :job AND lease_token = :lease
                    AND status = 'running' AND NOT cancel_requested
                    AND lease_until > clock_timestamp() FOR UPDATE
                """),
                params,
            ).scalar_one_or_none()
            if locked is None:
                return
            if (
                current
                and current.status == "pending_deletion"
                and current.version == params["version"]
                and uow.conn.execute(
                    text("SELECT :delete_after <= clock_timestamp()"),
                    {"delete_after": current.delete_after},
                ).scalar_one()
            ):
                uow.conn.execute(
                    text("""
                        UPDATE findocs.jobs SET
                            status = CASE WHEN status = 'queued' THEN 'cancelled' ELSE status END,
                            cancel_requested = true,
                            finished_at = CASE WHEN status = 'queued' THEN now()
                                               ELSE finished_at END,
                            updated_at = now()
                        WHERE workspace_id = :ws AND id <> :job AND status IN ('queued', 'running')
                    """),
                    params,
                )
                uow.conn.execute(
                    text("""
                        UPDATE findocs.blob_objects SET state = 'deleting',
                            not_before = now() + interval '24 hours', updated_at = now()
                        WHERE workspace_id = :ws
                    """),
                    params,
                )
                uow.conn.execute(
                    text("UPDATE findocs.documents SET folder_id = NULL WHERE workspace_id = :ws"),
                    params,
                )
                uow.conn.execute(text("DELETE FROM findocs.workspaces WHERE id = :ws"), params)
                uow.conn.execute(
                    text("""
                        INSERT INTO findocs.deletion_journal
                            (entity_type, entity_id, workspace_id, action, entity_version)
                        VALUES ('workspace', :ws, :ws, 'purged', :version + 1)
                    """),
                    params,
                )
            self.finish_locked_job(uow, lease)
            uow.commit()

    @staticmethod
    def finish_locked_job(uow, lease):
        uow.conn.execute(
            text("""
                UPDATE findocs.jobs SET status = 'succeeded', lease_token = NULL,
                    lease_until = NULL, locked_by = NULL,
                    finished_at = now(), updated_at = now()
                WHERE id = :job
            """),
            {"job": lease.job_id},
        )

    def purge(self, lease):
        params = {"doc": lease.document_id, "job": lease.job_id, "lease": lease.lease_token}
        with self.job_transaction() as uow:
            row = uow.conn.execute(
                text("""
                SELECT deleted_at FROM findocs.documents WHERE id=:doc FOR UPDATE
                """),
                params,
            ).one_or_none()
            locked = uow.conn.execute(
                text("""
                SELECT lease_until FROM findocs.jobs WHERE id=:job AND lease_token=:lease
                    AND status='running' FOR UPDATE
                """),
                params,
            ).one_or_none()
            if locked is None or locked.lease_until <= datetime.now(UTC):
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
        # Maintenance tasks are independent: a failed transaction must not starve others.
        for name, operation in (
            ("reaper", self.reap),
            ("workspace purge recovery", self.recover_workspace_purges),
            ("document purge recovery", self.recover_document_purges),
            ("retention", self.retention),
            ("retired vectors", self.cleanup_vectors),
            ("pending chats", lambda: self.recover_chats(timeout_seconds)),
            (
                "blob gc",
                lambda: BlobGarbageCollector().cleanup_batch(
                    self.factory, self.storage, statement_timeout_ms=2000
                ),
            ),
        ):
            try:
                operation()
            except Exception as exc:
                metrics.event(logger, logging.ERROR, f"{name}.{type(exc).__name__}")

    def cleanup_vectors(self):
        with self.job_transaction() as uow:
            uow.embeddings.cleanup_retired(500)
            uow.commit()

    def reap(self):
        with self.factory.begin_service() as uow:
            _, self.reaper_cursor = uow.jobs.reap_expired_page(
                after=self.reaper_cursor, statement_timeout_ms=2000
            )

    def recover_workspace_purges(self):
        # Bounded retries after exhausted attempts; lock the workspace to serialize sweepers.
        with self.job_transaction() as uow:
            workspaces = uow.conn.execute(
                text("""
                SELECT w.id, w.version FROM findocs.workspaces w
                WHERE w.status = 'pending_deletion' AND w.delete_after <= clock_timestamp()
                  AND NOT EXISTS (
                      SELECT 1 FROM findocs.jobs j WHERE j.workspace_id = w.id
                      AND j.kind = 'purge_workspace' AND j.status IN ('queued', 'running')
                  ) AND NOT EXISTS (
                      SELECT 1 FROM findocs.jobs j WHERE j.workspace_id = w.id
                      AND j.kind = 'purge_workspace' AND j.status = 'failed'
                      AND j.finished_at > clock_timestamp() - interval '8 minutes'
                  )
                ORDER BY w.delete_after, w.id LIMIT 100 FOR UPDATE SKIP LOCKED
            """)
            ).all()
            # A concurrent sweep can commit after the SELECT snapshot but before
            # we lock the row. Recheck under the locks with a fresh READ COMMITTED snapshot.
            if workspaces:
                busy = set(
                    uow.conn.scalars(
                        text("""
                        SELECT workspace_id FROM findocs.jobs
                        WHERE workspace_id = ANY(:ids) AND kind = 'purge_workspace'
                          AND (status IN ('queued', 'running') OR
                               (status = 'failed' AND finished_at >
                                clock_timestamp() - interval '8 minutes'))
                    """),
                        {"ids": [row.id for row in workspaces]},
                    )
                )
                workspaces = [row for row in workspaces if row.id not in busy]
            for workspace in workspaces:
                uow.jobs.enqueue(
                    uow,
                    "purge_workspace",
                    f"purge_ws:{workspace.id}:{workspace.version}",
                    workspace_id=workspace.id,
                    document_id=None,
                    payload={"version": workspace.version},
                    max_attempts=5,
                )
            uow.commit()
            if workspaces:
                metrics.event(logger, logging.WARNING, "workspace_purge_requeued")

    def recover_document_purges(self):
        # Lock tombstones before inspecting jobs, matching delete/publish/purge lock order.
        with self.job_transaction() as uow:
            documents = uow.conn.execute(
                text("""
                SELECT d.id, d.workspace_id FROM findocs.documents d
                WHERE d.deleted_at IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM findocs.jobs j WHERE j.document_id = d.id
                      AND j.kind = 'purge_document' AND j.status IN ('queued', 'running')
                  ) AND NOT EXISTS (
                      SELECT 1 FROM findocs.jobs j WHERE j.document_id = d.id
                      AND j.kind = 'purge_document' AND j.status = 'failed'
                      AND j.finished_at > clock_timestamp() - interval '8 minutes'
                  )
                ORDER BY d.deleted_at, d.id LIMIT 100 FOR UPDATE SKIP LOCKED
                """)
            ).all()
            # A concurrent sweep can commit after the SELECT snapshot but before
            # we lock the row. Recheck under the locks with a fresh READ COMMITTED snapshot.
            if documents:
                busy = set(
                    uow.conn.scalars(
                        text("""
                        SELECT document_id FROM findocs.jobs
                        WHERE document_id = ANY(:ids) AND kind = 'purge_document'
                          AND (status IN ('queued', 'running') OR
                               (status = 'failed' AND finished_at >
                                clock_timestamp() - interval '8 minutes'))
                    """),
                        {"ids": [row.id for row in documents]},
                    )
                )
                documents = [row for row in documents if row.id not in busy]
            for document in documents:
                uow.jobs.enqueue(
                    uow,
                    "purge_document",
                    f"purge_doc:{document.id}",
                    workspace_id=document.workspace_id,
                    document_id=document.id,
                    max_attempts=5,
                )
            uow.commit()
            if documents:
                metrics.event(logger, logging.WARNING, "document_purge_requeued")

    def retention(self):
        with self.factory.begin_service() as uow:
            uow.conn.execute(text("SET LOCAL statement_timeout = '2s'"))
            PgRetentionRepository(uow.conn).cleanup_batch()
            uow.commit()

    def recover_chats(self, timeout_seconds):
        with self.factory.begin_service() as uow:
            uow.conn.execute(text("SET LOCAL statement_timeout = '2s'"))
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


def run_iteration(worker, timeout_seconds, next_sweep):
    if time.monotonic() >= next_sweep:
        # A failed maintenance pass must not starve the processing queue.
        next_sweep = time.monotonic() + 60
        try:
            worker.sweep(timeout_seconds)
        except Exception as exc:
            metrics.event(logger, logging.ERROR, f"sweep.{type(exc).__name__}")
    try:
        if not worker.run_one():
            time.sleep(0.5)
    except Exception as exc:
        metrics.event(logger, logging.ERROR, f"iteration.{type(exc).__name__}")
        time.sleep(2)
    return next_sweep


def wait_for_database(factory, mode):
    for delay in (1, 2, 4, 8, 15, 30, 30):
        try:
            database_owner(factory, mode)
            return
        except OperationalError:
            metrics.event(logger, logging.WARNING, "database_unavailable")
            time.sleep(delay)
    database_owner(factory, mode)


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    config = AlphaSettings()
    if config.worker_database_url is None:
        raise SystemExit("Требуется FINDOCS_WORKER_DATABASE_URL.")
    engine = create_db_engine(config.worker_database_url.get_secret_value())
    try:
        factory = UnitOfWorkFactory(engine, engine)
        try:
            wait_for_database(factory, config.auth_mode)
        except Exception as exc:
            metrics.event(logger, logging.ERROR, f"database_mode.{type(exc).__name__}")
            raise SystemExit("Не удалось подтвердить режим БД для воркера.") from None
        if (config.blob_dir / "restore_in_progress").exists():
            raise SystemExit("Восстановление данных не завершено.")
        worker = Worker(factory, LocalBlobStorage(config.blob_dir), config)
        next_sweep = 0.0
        with metrics.scrape(config.metrics_port, metrics.WorkerGauges(factory, config.blob_dir)):
            while not (config.blob_dir / "restore_in_progress").exists():
                next_sweep = run_iteration(worker, config.llm_timeout_seconds, next_sweep)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
