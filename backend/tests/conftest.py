from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from app.repositories.db import create_db_engine

WORKER_DSN = os.environ.get(
    "FINDOCS_TEST_WORKER_DATABASE_URL",
    "postgresql+psycopg://findocs_worker:findocs_worker_dev@127.0.0.1:5432/findocs",
)


@pytest.fixture(scope="session", autouse=True)
def _clean_stale_jobs_before_db_session() -> None:
    """DEF-02: старые задачи в findocs.jobs от прошлых прогонов не должны влиять на новые."""
    if os.environ.get("FINDOCS_REQUIRE_DB_TESTS") != "1":
        return
    engine = create_db_engine(WORKER_DSN)
    try:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM findocs.jobs"))
    finally:
        engine.dispose()
