"""Release registration slots owned by one PostgreSQL test module."""

from contextlib import contextmanager
from functools import wraps

import pytest
from sqlalchemy import text

from app.repositories.auth import PgUserRepository
from app.repositories.db import create_db_engine


@contextmanager
def isolated_accounts(dsn: str):
    created = []
    create = PgUserRepository.create_with_personal_workspace

    @wraps(create)
    def track(repo, **kwargs):
        result = create(repo, **kwargs)
        created.append(result.user.id)
        return result

    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(PgUserRepository, "create_with_personal_workspace", track)
            yield
    finally:
        if created:
            engine = create_db_engine(dsn)
            try:
                with engine.begin() as conn:
                    # Rolled-back inserts and accounts deleted by tests need no cleanup.
                    ids = conn.scalars(
                        text("""
                        SELECT id FROM findocs.users
                        WHERE id = ANY(:ids) AND NOT is_system AND status <> 'deleted'
                        FOR UPDATE
                    """),
                        {"ids": created},
                    ).all()
                    users = PgUserRepository(conn)
                    for user_id in ids:
                        users.soft_delete(user_id)
            finally:
                engine.dispose()
