import os

import pytest
from queue_isolation import isolate_existing_jobs

from app.repositories.db import create_db_engine


@pytest.fixture
def isolated_worker_queue():
    dsn = os.getenv("FINDOCS_TEST_WORKER_DATABASE_URL")
    if not dsn:
        if os.getenv("FINDOCS_REQUIRE_DB_TESTS") == "1":
            pytest.fail("FINDOCS_TEST_WORKER_DATABASE_URL required")
        pytest.skip("PostgreSQL worker test DSN required")
    engine = create_db_engine(dsn)
    try:
        with isolate_existing_jobs(engine):
            yield
    finally:
        engine.dispose()
