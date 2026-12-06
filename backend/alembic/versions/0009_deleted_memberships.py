"""Remove memberships left by accounts deleted while a workspace was pending."""

from alembic import op

revision = "0009_deleted_memberships"
down_revision = "0008_member_limit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        WITH removed AS (
            DELETE FROM findocs.workspace_members m
            USING findocs.workspaces w, findocs.users u
            WHERE w.id = m.workspace_id AND w.kind = 'shared'
              AND u.id = m.user_id AND u.status = 'deleted' AND m.role <> 'owner'
            RETURNING m.user_id, m.workspace_id
        )
        INSERT INTO findocs.deletion_journal (entity_type, entity_id, workspace_id, action)
        SELECT 'membership', user_id, workspace_id, 'removed' FROM removed
    """)


def downgrade() -> None:
    # Deleted accounts cannot regain membership.
    pass
