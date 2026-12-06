"""0002_auth: sessions, one-time tokens, throttle, invitations."""

from pathlib import Path

from alembic import op

revision = "0002_auth"
down_revision = "0001_core"
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parents[3] / "docs" / "mvp2.0" / "sql"


def _exec_sql(sql: str) -> None:
    raw = op.get_bind().connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(sql, prepare=False)
        cur.execute("SET ROLE findocs_owner")


def upgrade() -> None:
    _exec_sql((SQL_DIR / "0002_auth.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    _exec_sql((SQL_DIR / "down" / "0002_auth.down.sql").read_text(encoding="utf-8"))
