"""Enforce consistent member capacity under concurrent invitation acceptance."""

from alembic import op

revision = "0008_member_limit"
down_revision = "0007_deletion_journal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""

CREATE FUNCTION findocs.check_workspace_member_limit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.workspace_id = OLD.workspace_id THEN
        RETURN NEW;
    END IF;
    PERFORM 1 FROM workspaces WHERE id = NEW.workspace_id FOR UPDATE;
    IF (SELECT count(*) FROM workspace_members WHERE workspace_id = NEW.workspace_id) >= 200 THEN
        RAISE EXCEPTION 'member_limit_reached' USING ERRCODE = '23514',
            CONSTRAINT = 'workspace_members_max_200';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION findocs.check_workspace_member_limit() FROM PUBLIC;
CREATE TRIGGER workspace_members_limit
    BEFORE INSERT OR UPDATE OF workspace_id ON findocs.workspace_members
    FOR EACH ROW EXECUTE FUNCTION findocs.check_workspace_member_limit();
CREATE OR REPLACE FUNCTION findocs.app_accept_invitation(p_token_hash bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE
    me  uuid := app_current_user_id();
    inv workspace_invitations%ROWTYPE;
    target_workspace uuid;
BEGIN
    IF me IS NULL OR NOT EXISTS (SELECT 1 FROM users WHERE id = me AND status = 'active') THEN
        RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '42501';
    END IF;
    SELECT w.id INTO target_workspace FROM workspace_invitations i
    JOIN workspaces w ON w.id = i.workspace_id
    WHERE i.token_hash = p_token_hash AND i.status = 'pending'
      AND i.expires_at > clock_timestamp() AND w.kind = 'shared' AND w.status = 'active'
    FOR UPDATE OF w;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'invitation_not_found' USING ERRCODE = 'P0002';
    END IF;
    SELECT i.* INTO inv FROM workspace_invitations i
    JOIN workspaces w ON w.id = i.workspace_id
    WHERE i.token_hash = p_token_hash AND i.status = 'pending'
      AND i.expires_at > clock_timestamp() AND i.workspace_id = target_workspace
      AND w.status = 'active' AND w.kind = 'shared'
    FOR UPDATE OF i;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'invitation_not_found' USING ERRCODE = 'P0002';
    END IF;
    IF EXISTS (SELECT 1 FROM workspace_members
               WHERE workspace_id = inv.workspace_id AND user_id = me) THEN
        RAISE EXCEPTION 'already_member' USING ERRCODE = '23505';
    END IF;
    INSERT INTO workspace_members (workspace_id, user_id, role, added_by)
    VALUES (inv.workspace_id, me, inv.role, inv.invited_by);
    UPDATE workspace_invitations SET status = 'accepted', accepted_by = me, responded_at = now()
    WHERE id = inv.id;
    RETURN inv.workspace_id;
END $$;
    """)


def downgrade() -> None:
    op.execute("""
DROP TRIGGER workspace_members_limit ON findocs.workspace_members;
DROP FUNCTION findocs.check_workspace_member_limit();
CREATE OR REPLACE FUNCTION findocs.app_accept_invitation(p_token_hash bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE
    me  uuid := app_current_user_id();
    inv workspace_invitations%ROWTYPE;
BEGIN
    IF me IS NULL OR NOT EXISTS (SELECT 1 FROM users WHERE id = me AND status = 'active') THEN
        RAISE EXCEPTION 'unauthenticated' USING ERRCODE = '42501';
    END IF;
    SELECT i.* INTO inv FROM workspace_invitations i
    JOIN workspaces w ON w.id = i.workspace_id
    WHERE i.token_hash = p_token_hash AND i.status = 'pending' AND i.expires_at > now()
      AND w.status = 'active' AND w.kind = 'shared'
    FOR UPDATE OF i;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'invitation_not_found' USING ERRCODE = 'P0002';
    END IF;
    IF EXISTS (SELECT 1 FROM workspace_members
               WHERE workspace_id = inv.workspace_id AND user_id = me) THEN
        RAISE EXCEPTION 'already_member' USING ERRCODE = '23505';
    END IF;
    INSERT INTO workspace_members (workspace_id, user_id, role, added_by)
    VALUES (inv.workspace_id, me, inv.role, inv.invited_by);
    UPDATE workspace_invitations SET status = 'accepted', accepted_by = me, responded_at = now()
    WHERE id = inv.id;
    RETURN inv.workspace_id;
END $$;
    """)
