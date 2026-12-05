"""Index bounded retention sweeps for Alpha.

Revision ID: 0005_alpha_retention
Revises: 0004_runtime_mode
"""

from alembic import op

revision = "0005_alpha_retention"
down_revision = "0004_runtime_mode"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "CREATE INDEX auth_sessions_retention_idx ON findocs.auth_sessions "
        "(LEAST(idle_expires_at, expires_at), id)"
    )
    op.execute(
        "CREATE INDEX one_time_tokens_retention_idx ON findocs.one_time_tokens (expires_at, id)"
    )
    op.execute("CREATE INDEX audit_events_retention_idx ON findocs.audit_events (occurred_at, id)")
    op.execute(
        "CREATE INDEX auth_throttle_retention_idx ON findocs.auth_throttle (window_start, key)"
    )


def downgrade():
    op.execute("DROP INDEX findocs.auth_throttle_retention_idx")
    op.execute("DROP INDEX findocs.audit_events_retention_idx")
    op.execute("DROP INDEX findocs.one_time_tokens_retention_idx")
    op.execute("DROP INDEX findocs.auth_sessions_retention_idx")
