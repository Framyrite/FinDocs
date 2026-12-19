from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from app.repositories.auth import (
    PgSessionRepository,
    PgThrottleRepository,
    PgTokenRepository,
    PgUserRepository,
)
from app.repositories.blobs import PgBlobRecordRepository
from app.repositories.chats import PgChatRepository
from app.repositories.documents import PgDocumentRepository
from app.repositories.embeddings import PgEmbeddingRepository
from app.repositories.folders import PgFolderRepository
from app.repositories.gc import PgAuditRepository, PgDeletionJournalRepository
from app.repositories.invitations import PgInvitationRepository
from app.repositories.jobs import PgJobRepository
from app.repositories.monitoring import PgMonitoring
from app.repositories.preview import PgPreviewRepository
from app.repositories.processing import PgProcessingRepository
from app.repositories.recovery import PgRecovery
from app.repositories.scope import PgScopeResolver
from app.repositories.workspaces import PgWorkspaceRepository


class UnitOfWork:
    """Единица работы (одна явная транзакция)."""

    def __init__(self, conn: Connection, *, worker_engine: Engine | None = None) -> None:
        self.conn = conn
        self.users = PgUserRepository(conn)
        self.workspaces = PgWorkspaceRepository(conn)
        self.invitations = PgInvitationRepository(conn)
        self.sessions = PgSessionRepository(conn)
        self.tokens = PgTokenRepository(conn)
        self.throttle = PgThrottleRepository(conn)
        self.blobs = PgBlobRecordRepository(conn)
        self.documents = PgDocumentRepository(conn)
        self.folders = PgFolderRepository(conn)
        self.preview = PgPreviewRepository(conn, self.documents)
        self.embeddings = PgEmbeddingRepository(conn)
        self.processing = PgProcessingRepository(conn)
        self.monitoring = PgMonitoring(conn)
        self.jobs = PgJobRepository(conn, worker_engine=worker_engine)
        self.audit = PgAuditRepository(conn)
        self.deletions = PgDeletionJournalRepository(conn)
        self.chats = PgChatRepository(conn)
        self.scope = PgScopeResolver(conn)
        self._committed = False

    def commit(self) -> None:
        self.conn.commit()
        self._committed = True

    def rollback(self) -> None:
        self.conn.rollback()


class UnitOfWorkFactory:
    """Фабрика транзакций: begin(user_id) для findocs_app и begin_service() для findocs_worker."""

    def __init__(self, app_engine: Engine, worker_engine: Engine | None = None) -> None:
        self._app_engine = app_engine
        self._worker_engine = worker_engine

    @contextmanager
    def begin(self, user_id: UUID | None = None) -> Iterator[UnitOfWork]:
        with self._app_engine.connect() as conn:
            uow = UnitOfWork(conn, worker_engine=self._worker_engine)
            try:
                if user_id is not None:
                    conn.execute(
                        text("SELECT set_config('findocs.user_id', :uid, true)"),
                        {"uid": str(user_id)},
                    )
                yield uow
                if not uow._committed:
                    conn.rollback()
            except Exception:
                conn.rollback()
                raise

    @contextmanager
    def begin_service(self) -> Iterator[UnitOfWork]:
        if self._worker_engine is None:
            raise RuntimeError("worker_engine is not configured")
        with self._worker_engine.connect() as conn:
            uow = UnitOfWork(conn, worker_engine=self._worker_engine)
            uow.recovery = PgRecovery(conn, self._worker_engine)
            try:
                yield uow
                if not uow._committed:
                    conn.rollback()
            except Exception:
                conn.rollback()
                raise
