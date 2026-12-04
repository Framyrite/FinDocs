"""Schedule delayed workspace deletion even when the workspace is archived."""

from alembic import op

revision = "0005_workspace_purge"
down_revision = "0004_runtime_mode"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION findocs.schedule_workspace_purge(
            ws uuid, next_version integer, days integer, job_id uuid
        ) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = findocs, pg_catalog AS $$
        DECLARE due_at timestamptz;
        BEGIN
            IF NOT app_is_owner(ws) OR days < 1 THEN
                RAISE EXCEPTION 'forbidden' USING ERRCODE = '42501';
            END IF;
            UPDATE workspaces SET status = 'pending_deletion', archived_at = NULL,
                delete_after = now() + make_interval(days => days),
                updated_at = now(), version = next_version
            WHERE id = ws AND kind = 'shared' AND status IN ('active', 'archived')
              AND version = next_version - 1
            RETURNING delete_after INTO due_at;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'workspace_not_found' USING ERRCODE = 'P0002';
            END IF;
            INSERT INTO jobs (id, kind, dedup_key, workspace_id, payload, run_after)
            VALUES (job_id, 'purge_workspace', 'purge_ws:' || ws || ':' || next_version, ws,
                    jsonb_build_object('version', next_version), due_at);
            INSERT INTO deletion_journal (entity_type, entity_id, workspace_id, action)
            VALUES ('workspace', ws, ws, 'pending_deletion');
        END $$;
        REVOKE ALL ON FUNCTION findocs.schedule_workspace_purge(uuid, integer, integer, uuid)
            FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION findocs.schedule_workspace_purge(uuid, integer, integer, uuid)
            TO findocs_app;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION findocs.schedule_workspace_purge(uuid, integer, integer, uuid)")
