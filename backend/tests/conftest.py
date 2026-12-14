from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.repositories.db import create_db_engine

WORKER_DSN = os.environ.get(
    "FINDOCS_TEST_WORKER_DATABASE_URL",
    "postgresql+psycopg://findocs_worker:findocs_worker_dev@127.0.0.1:5432/findocs",
)
_SAFE_LOCAL_HOSTS = {"127.0.0.1", "localhost", "postgres"}


def _assert_safe_test_db(dsn: str, current_db: str) -> None:
    env = os.environ.get("FINDOCS_ENV", "test").strip().lower()
    if env in {"stand", "prod", "production"}:
        raise RuntimeError(f"Refusing to clean findocs.jobs in non-test FINDOCS_ENV={env!r}")
    url = make_url(dsn)
    if (url.host or "").lower() not in _SAFE_LOCAL_HOSTS:
        raise RuntimeError(f"Refusing to clean findocs.jobs on non-local host {url.host!r}")
    if current_db != "findocs_test" and "test" not in current_db and current_db != "findocs":
        raise RuntimeError(f"Refusing to clean findocs.jobs in database {current_db!r}")


@pytest.fixture(scope="session", autouse=True)
def _clean_stale_jobs_before_db_session() -> None:
    """DEF-02: очищаем только тестовые задачи в findocs.jobs на изолированной тестовой БД."""
    if os.environ.get("FINDOCS_REQUIRE_DB_TESTS") != "1":
        return
    engine = create_db_engine(WORKER_DSN)
    try:
        with engine.begin() as conn:
            current_db = conn.execute(text("SELECT current_database()")).scalar_one()
            _assert_safe_test_db(WORKER_DSN, current_db)
            conn.execute(
                text("""
                    DELETE FROM findocs.jobs j
                    WHERE j.workspace_id IN (
                        SELECT wm.workspace_id
                        FROM findocs.workspace_members wm
                        JOIN findocs.users u ON u.id = wm.user_id
                        WHERE u.email LIKE '%@example.test'
                           OR u.email LIKE 'deleted+%@invalid'
                    )
                    OR j.workspace_id IN (
                        SELECT w.id
                        FROM findocs.workspaces w
                        JOIN findocs.users u ON u.id = w.personal_owner_id
                        WHERE u.email LIKE '%@example.test'
                           OR u.email LIKE 'deleted+%@invalid'
                    )
                    OR NOT EXISTS (
                        SELECT 1 FROM findocs.workspaces w WHERE w.id = j.workspace_id
                    )
                """)
            )
    finally:
        engine.dispose()
