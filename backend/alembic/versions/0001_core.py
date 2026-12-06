"""0001_core: users, workspaces, folders, documents, runs, jobs, audit, RLS."""

from pathlib import Path

from alembic import op

revision = "0001_core"
down_revision = None
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parents[3] / "docs" / "mvp2.0" / "sql"


def _exec_sql(sql: str) -> None:
    raw = op.get_bind().connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(sql, prepare=False)
        cur.execute("SET ROLE findocs_owner")


def upgrade() -> None:
    _exec_sql((SQL_DIR / "0001_core.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    _exec_sql((SQL_DIR / "down" / "0001_core.down.sql").read_text(encoding="utf-8"))
