"""Preserve version and deadline on deletion journal entries."""

from alembic import op

revision = "0007_deletion_journal"
down_revision = "0006_account_deletion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE findocs.deletion_journal
            ADD COLUMN entity_version integer CHECK (entity_version > 0),
            ADD COLUMN details jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(details) = 'object');

        CREATE FUNCTION findocs.enrich_deletion_entry() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
        DECLARE due_at timestamptz;
        BEGIN
            IF NEW.entity_type = 'workspace' AND NEW.action IN ('pending_deletion', 'restored') THEN
                SELECT version, delete_after INTO NEW.entity_version, due_at
                FROM workspaces WHERE id = NEW.entity_id;
                IF NEW.action = 'pending_deletion' THEN
                    NEW.details := jsonb_build_object('delete_after', due_at);
                END IF;
            ELSIF NEW.entity_type = 'document' AND NEW.action = 'soft_deleted' THEN
                SELECT version INTO NEW.entity_version FROM documents WHERE id = NEW.entity_id;
            END IF;
            RETURN NEW;
        END $$;
        REVOKE ALL ON FUNCTION findocs.enrich_deletion_entry() FROM PUBLIC;
        CREATE TRIGGER deletion_journal_enrich BEFORE INSERT ON findocs.deletion_journal
            FOR EACH ROW EXECUTE FUNCTION findocs.enrich_deletion_entry();

        CREATE OR REPLACE FUNCTION findocs.trg_chats_deletion_journal() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
        BEGIN
            INSERT INTO deletion_journal
                (entity_type, entity_id, workspace_id, action, entity_version)
            VALUES ('chat', OLD.id, OLD.workspace_id, 'deleted', OLD.version + 1);
            RETURN NULL;
        END $$;
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION findocs.trg_chats_deletion_journal() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
        BEGIN
            INSERT INTO deletion_journal (entity_type, entity_id, workspace_id, action)
            VALUES ('chat', OLD.id, OLD.workspace_id, 'deleted');
            RETURN NULL;
        END $$;
        DROP TRIGGER deletion_journal_enrich ON findocs.deletion_journal;
        DROP FUNCTION findocs.enrich_deletion_entry();
        ALTER TABLE findocs.deletion_journal DROP COLUMN details, DROP COLUMN entity_version;
    """)
