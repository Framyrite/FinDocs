"""Keep a serial PostgreSQL test worker away from earlier tests' jobs."""

from contextlib import contextmanager

from sqlalchemy import Engine, text


@contextmanager
def isolate_existing_jobs(engine: Engine):
    # claim and the reaper use SKIP LOCKED. A separate connection keeps these
    # locks across worker commits. Closing it rolls back even if the test fails.
    # Only jobs present at entry are covered. Parallel suites need separate DBs.
    with engine.connect() as guard:
        guard.execute(text("SET LOCAL lock_timeout = '5s'"))
        guard.execute(
            text("""
            SELECT id FROM findocs.jobs
            WHERE status IN ('queued', 'running')
            ORDER BY id FOR UPDATE
        """)
        ).all()
        yield
