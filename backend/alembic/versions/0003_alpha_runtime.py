"""Grant the application read access to its migration revision."""

from alembic import op

revision = "0003_alpha_runtime"
down_revision = "0003_chats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON findocs.alembic_version TO findocs_app")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON findocs.alembic_version FROM findocs_app")
