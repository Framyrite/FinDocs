"""Initialize a dedicated, empty dev/test database for the legacy runtime."""

from uuid import uuid4

from sqlalchemy import text

from app.core.alpha_config import AlphaSettings
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory


def initialize(factory):
    with factory.begin() as uow:
        uow.conn.execute(text("LOCK TABLE findocs.users IN ACCESS EXCLUSIVE MODE"))
        uow.conn.execute(text("SELECT mode FROM findocs.runtime_mode FOR UPDATE")).one()
        if uow.conn.execute(text("SELECT EXISTS (SELECT 1 FROM findocs.users)")).scalar_one():
            raise ValueError("Legacy требует пустую отдельную БД.")
        owner, workspace = uuid4(), uuid4()
        uow.users.create_with_personal_workspace(
            user_id=owner,
            workspace_id=workspace,
            email=f"legacy-{owner}@invalid",
            password_hash="!",
            recovery_code_hash=b"\0" * 32,
            display_name="Legacy",
        )
        uow.conn.execute(
            text("""
            UPDATE findocs.users SET is_system=true, recovery_code_hash=NULL
            WHERE id=:owner
        """),
            {"owner": owner},
        )
        uow.conn.execute(
            text("""
            UPDATE findocs.runtime_mode SET mode='legacy_single_user', owner_id=:owner
        """),
            {"owner": owner},
        )
        uow.commit()


def main():
    config = AlphaSettings()
    if config.env not in ("dev", "test") or config.database_url is None:
        raise ValueError("Нужны dev/test и DSN владельца отдельной БД.")
    engine = create_db_engine(config.database_url.get_secret_value())
    try:
        initialize(UnitOfWorkFactory(engine))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
