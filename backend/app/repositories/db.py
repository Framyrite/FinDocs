from __future__ import annotations

from typing import Any

from psycopg.pq import TransactionStatus
from sqlalchemy import Engine, create_engine, event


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
        hide_parameters=True,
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
