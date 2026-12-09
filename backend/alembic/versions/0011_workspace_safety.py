"""Serialize membership limits and protect concurrent access and preview reads."""

from alembic import op

revision = "0011_workspace_safety"
down_revision = "0010_beta_alpha_merge"
branch_labels = None
depends_on = None


ACCEPT_INVITATION_0008 = """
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
"""

ACCEPT_INVITATION_WITH_USER_LOCK = """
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
    PERFORM 1 FROM users WHERE id = me AND status = 'active' FOR UPDATE;
    IF NOT FOUND THEN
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
"""


def upgrade():
    op.execute("""
CREATE FUNCTION findocs.limit_user_workspaces() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.user_id = OLD.user_id THEN
        RETURN NEW;
    END IF;
    PERFORM 1 FROM users WHERE id = NEW.user_id FOR UPDATE;
    IF (SELECT count(*) FROM workspace_members WHERE user_id = NEW.user_id) >= 100 THEN
        RAISE EXCEPTION 'workspace_limit_reached' USING ERRCODE = '23514',
            CONSTRAINT = 'workspace_members_max_100_per_user';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION findocs.limit_user_workspaces() FROM PUBLIC;
CREATE TRIGGER workspace_members_00_user_limit
    BEFORE INSERT OR UPDATE OF workspace_id, user_id ON findocs.workspace_members
    FOR EACH ROW EXECUTE FUNCTION findocs.limit_user_workspaces();

CREATE FUNCTION findocs.lock_membership_user(ws uuid, target uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
BEGIN
    IF app_current_user_id() IS NULL OR NOT (app_is_owner(ws) OR app_current_user_id() = target)
       OR NOT EXISTS (SELECT 1 FROM workspace_members WHERE workspace_id = ws AND user_id = target)
    THEN RETURN false; END IF;
    PERFORM 1 FROM users WHERE id = target FOR UPDATE;
    RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION findocs.lock_membership_user(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION findocs.lock_membership_user(uuid, uuid) TO findocs_app;

CREATE FUNCTION findocs.lock_workspace_content_access(ws uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE me uuid := app_current_user_id();
BEGIN
    IF me IS NULL OR NOT EXISTS (
        SELECT 1 FROM workspace_members WHERE workspace_id = ws AND user_id = me
    ) THEN RETURN false; END IF;
    PERFORM 1 FROM users WHERE id = me AND status = 'active' FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM 1 FROM workspace_members WHERE workspace_id = ws AND user_id = me FOR SHARE;
    RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION findocs.lock_workspace_content_access(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION findocs.lock_workspace_content_access(uuid) TO findocs_app;

CREATE FUNCTION findocs.lock_preview_run(ws uuid, doc uuid, run uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
DECLARE run_status text;
BEGIN
    IF NOT app_is_member(ws) THEN RETURN NULL; END IF;
    SELECT r.status INTO run_status FROM processing_runs r
    JOIN documents d ON d.id = r.document_id AND d.workspace_id = r.workspace_id
    WHERE r.workspace_id = ws AND r.document_id = doc AND r.id = run
      AND d.deleted_at IS NULL AND d.status = 'ready'
      AND (r.superseded_at IS NULL OR r.superseded_at > now() - interval '30 days')
    FOR KEY SHARE OF r;
    RETURN run_status;
END $$;
REVOKE ALL ON FUNCTION findocs.lock_preview_run(uuid, uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION findocs.lock_preview_run(uuid, uuid, uuid) TO findocs_app;
    """)
    op.execute(ACCEPT_INVITATION_WITH_USER_LOCK)


def downgrade():
    op.execute(ACCEPT_INVITATION_0008)
    op.execute("""
DROP FUNCTION findocs.lock_preview_run(uuid, uuid, uuid);
DROP FUNCTION findocs.lock_workspace_content_access(uuid);
DROP FUNCTION findocs.lock_membership_user(uuid, uuid);
DROP TRIGGER workspace_members_00_user_limit ON findocs.workspace_members;
DROP FUNCTION findocs.limit_user_workspaces();
    """)
