from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from psycopg.pq import TransactionStatus
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import Connection

from app.repositories.auth import (
    PgSessionRepository,
    PgThrottleRepository,
    PgTokenRepository,
    PgUserRepository,
)


def create_db_engine(
    database_url: str,
    *,
    pool_size: int = 5,
    max_overflow: int = 5,
) -> Engine:
    """Создаёт SQLAlchemy Engine со сбросом findocs.user_id при возврате соединения в пул."""
    engine = create_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
    )

    @event.listens_for(engine, "checkin")
    def _reset_rls_context(dbapi_connection: Any, connection_record: Any) -> None:
        try:
            if dbapi_connection.info.transaction_status != TransactionStatus.IDLE:
                dbapi_connection.rollback()
            with dbapi_connection.cursor() as cur:
                cur.execute("RESET findocs.user_id")
            dbapi_connection.commit()
        except Exception:
            connection_record.invalidate()

    return engine


class AuthUnitOfWork:
    """Минимальный UnitOfWork для auth-репозиториев внутри одной транзакции."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn
        self.users = PgUserRepository(conn)
        self.sessions = PgSessionRepository(conn)
        self.tokens = PgTokenRepository(conn)
        self.throttle = PgThrottleRepository(conn)
        self._committed = False

    def commit(self) -> None:
        self.conn.commit()
        self._committed = True

    def rollback(self) -> None:
        self.conn.rollback()


class AuthUnitOfWorkFactory:
    """Фабрика транзакций с установкой RLS-контекста (set_config('findocs.user_id', ..., true))."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @contextmanager
    def begin(self, user_id: UUID | None = None) -> Iterator[AuthUnitOfWork]:
        with self._engine.connect() as conn:
            uow = AuthUnitOfWork(conn)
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
