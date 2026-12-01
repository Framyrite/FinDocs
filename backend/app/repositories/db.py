from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic
from typing import Any

from psycopg import Connection as PsycopgConnection
from psycopg import OperationalError as DriverOperationalError
from psycopg.pq import TransactionStatus
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

DEFAULT_CONNECT_TIMEOUT_SECONDS = 5
DATABASE_OPERATION_TIMEOUT_SECONDS = 15
DATABASE_PROBE_TIMEOUT_SECONDS = 5
SOCKET_POLL_SECONDS = 0.1


@dataclass
class _ProbeBudget:
    deadline: float
    reset_error: Exception | None = None


_probe_budget: ContextVar[_ProbeBudget | None] = ContextVar("db_probe_budget", default=None)


@contextmanager
def database_probe_budget():
    budget = _ProbeBudget(monotonic() + DATABASE_PROBE_TIMEOUT_SECONDS)
    token = _probe_budget.set(budget)
    try:
        yield
        if budget.reset_error is not None:
            raise OperationalError(None, None, budget.reset_error) from budget.reset_error
    finally:
        _probe_budget.reset(token)


class _BoundedConnection(PsycopgConnection):
    def wait(self, gen, interval=SOCKET_POLL_SECONDS):
        # This covers the driver's pre-ping, query, rollback, and connection reset.
        deadline = monotonic() + DATABASE_OPERATION_TIMEOUT_SECONDS
        budget = _probe_budget.get()
        if budget is not None:
            deadline = min(deadline, budget.deadline)

        def bounded():
            try:
                status = next(gen)
                while True:
                    ready = yield status
                    if monotonic() >= deadline:
                        self.close()
                        raise DriverOperationalError("PostgreSQL operation timed out")
                    status = gen.send(ready)
            except StopIteration as finished:
                return finished.value
            finally:
                gen.close()

        return super().wait(bounded(), min(interval or SOCKET_POLL_SECONDS, SOCKET_POLL_SECONDS))


def create_db_engine(
    database_url: str,
    *,
    pool_size: int = 5,
    max_overflow: int = 5,
) -> Engine:
    """Создаёт SQLAlchemy Engine со сбросом findocs.user_id при возврате соединения в пул."""
    url = make_url(database_url)
    if "connect_timeout" not in url.query:
        url = url.update_query_dict({"connect_timeout": str(DEFAULT_CONNECT_TIMEOUT_SECONDS)})
    engine = create_engine(
        url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=DATABASE_PROBE_TIMEOUT_SECONDS,
        pool_pre_ping=True,
        hide_parameters=True,
    )

    @event.listens_for(engine, "do_connect")
    def _connect(_dialect, _record, args, params):
        budget = _probe_budget.get()
        if budget is not None:
            remaining = budget.deadline - monotonic()
            if remaining < 2:
                # libpq uses a two-second minimum for any connection attempt.
                raise DriverOperationalError("PostgreSQL probe has no time left to connect")
            timeout = int(params["connect_timeout"])
            ceiling = int(remaining)
            params = {
                **params,
                "connect_timeout": min(timeout, ceiling) if timeout > 0 else ceiling,
            }
        return _BoundedConnection.connect(*args, **params)

    @event.listens_for(engine, "checkin")
    def _reset_rls_context(dbapi_connection: Any, connection_record: Any) -> None:
        if dbapi_connection is None:
            return
        try:
            if dbapi_connection.info.transaction_status != TransactionStatus.IDLE:
                dbapi_connection.rollback()
            with dbapi_connection.cursor() as cur:
                cur.execute("RESET findocs.user_id")
            dbapi_connection.commit()
        except Exception as exc:
            budget = _probe_budget.get()
            if budget is not None:
                budget.reset_error = exc
            connection_record.invalidate(exc)

    return engine
