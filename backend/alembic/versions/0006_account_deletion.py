"""Protect membership changes against concurrent account deletion."""

from alembic import op

revision = "0006_account_deletion"
down_revision = "0005_workspace_purge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION findocs.require_active_member() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
        BEGIN
            PERFORM 1 FROM users WHERE id = NEW.user_id AND status = 'active' FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'member_not_found' USING ERRCODE = 'P0002';
            END IF;
            RETURN NEW;
        END $$;
        REVOKE ALL ON FUNCTION findocs.require_active_member() FROM PUBLIC;
        CREATE TRIGGER workspace_members_require_active_user
            BEFORE INSERT OR UPDATE OF role, user_id ON findocs.workspace_members
            FOR EACH ROW EXECUTE FUNCTION findocs.require_active_member();
    """)


def downgrade() -> None:
    op.execute("""
        DROP TRIGGER workspace_members_require_active_user ON findocs.workspace_members;
        DROP FUNCTION findocs.require_active_member();
    """)
