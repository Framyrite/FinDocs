"""PostgreSQL retention boundaries and concurrent worker safety."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.repositories.db import create_db_engine
from app.repositories.retention import PgRetentionRepository

WORKER_DSN = os.getenv("FINDOCS_TEST_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not WORKER_DSN, reason="PostgreSQL worker test DSN required")


def test_retention_boundaries_and_batch():
    engine = create_db_engine(WORKER_DSN)
    user = uuid4()
    prefix = str(uuid4())
    try:
        with engine.connect() as conn:
            conn.execute(
                text(
                    "INSERT INTO findocs.users (id, email, password_hash, display_name) "
                    "VALUES (:id, :email, 'test', 'test')"
                ),
                {"id": user, "email": f"{prefix}@example.test"},
            )
            for table, days in (("auth_sessions", 30), ("one_time_tokens", 30)):
                for _name, offset in (
                    ("old", "- interval '1 second'"),
                    ("boundary", ""),
                    ("new", "+ interval '1 second'"),
                ):
                    row_id = uuid4()
                    params = {"id": row_id, "user": user, "hash": uuid4().bytes + uuid4().bytes}
                    if table == "auth_sessions":
                        conn.execute(
                            text(
                                "INSERT INTO findocs.auth_sessions "
                                "(id, user_id, token_hash, csrf_token_hash, "
                                "idle_expires_at, expires_at) "
                                f"VALUES (:id, :user, :hash, :hash, now() - interval '{days} days' "
                                f"{offset}, now() + interval '1 day')"
                            ),
                            params,
                        )
                    else:
                        conn.execute(
                            text(
                                "INSERT INTO findocs.one_time_tokens "
                                "(id, user_id, purpose, token_hash, issued_via, issued_by, "
                                "expires_at, consumed_at) VALUES (:id, :user, 'password_reset', "
                                f":hash, 'admin_cli', 'test', now() - interval '{days} days' "
                                f"{offset}, now())"
                            ),
                            params,
                        )
                if table == "auth_sessions":
                    conn.execute(
                        text("""INSERT INTO findocs.auth_sessions
                            (id, user_id, token_hash, csrf_token_hash, idle_expires_at, expires_at)
                            VALUES (:id, :user, :hash, :hash, now() + interval '1 day',
                                    now() - interval '30 days 1 second')"""),
                        {"id": uuid4(), "user": user, "hash": uuid4().bytes + uuid4().bytes},
                    )
                # The test rows are identified by their user rather than global table contents.
            for name, offset in (
                ("old", "- interval '1 second'"),
                ("boundary", ""),
                ("new", "+ interval '1 second'"),
            ):
                conn.execute(
                    text(
                        "INSERT INTO findocs.audit_events "
                        "(action, outcome, request_id, occurred_at) "
                        "VALUES ('test.retention', 'success', :request, "
                        f"now() - interval '180 days' {offset})"
                    ),
                    {"request": prefix + name},
                )
            for name, window, lock in (
                ("old", "2 days", None),
                ("boundary", "1 day", None),
                ("active", "2 days", "1 hour"),
                ("recent_lock", "2 days", "-1 hour"),
            ):
                conn.execute(
                    text(
                        "INSERT INTO findocs.auth_throttle "
                        "(key, window_start, attempts, locked_until) "
                        "VALUES (:key, now() - CAST(:window AS interval), 1, "
                        "CASE WHEN CAST(:lock AS text) IS NULL THEN NULL "
                        "ELSE now() + CAST(:lock AS interval) END)"
                    ),
                    {"key": prefix + name, "window": window, "lock": lock},
                )
            PgRetentionRepository(conn).cleanup_batch(batch_size=10000)
            for table in ("auth_sessions", "one_time_tokens"):
                assert (
                    conn.execute(
                        text(f"SELECT count(*) FROM findocs.{table} WHERE user_id = :user"),
                        {"user": user},
                    ).scalar_one()
                    == 2
                )
            names = set(
                conn.execute(
                    text(
                        "SELECT request_id FROM findocs.audit_events WHERE request_id LIKE :prefix"
                    ),
                    {"prefix": prefix + "%"},
                ).scalars()
            )
            assert names == {prefix + "boundary", prefix + "new"}
            keys = set(
                conn.execute(
                    text("SELECT key FROM findocs.auth_throttle WHERE key LIKE :prefix"),
                    {"prefix": prefix + "%"},
                ).scalars()
            )
            assert keys == {prefix + "boundary", prefix + "active", prefix + "recent_lock"}
            conn.rollback()
    finally:
        engine.dispose()
