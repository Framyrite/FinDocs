"""Record transaction and source generation for recovery journal events."""

from alembic import op

revision = "0015_recovery_journal"
down_revision = "0014_gc_barrier"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE findocs.recovery_source (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            source_id uuid NOT NULL
        );
        INSERT INTO findocs.recovery_source (source_id) VALUES (gen_random_uuid());
        GRANT SELECT, UPDATE ON findocs.recovery_source TO findocs_worker;
        ALTER TABLE findocs.deletion_journal
            ADD COLUMN source_id uuid;
        UPDATE findocs.deletion_journal
            SET source_id = (SELECT source_id FROM findocs.recovery_source);
        ALTER TABLE findocs.deletion_journal ALTER COLUMN source_id SET NOT NULL;
        CREATE FUNCTION findocs.assign_recovery_identity() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = findocs, pg_catalog AS $$
        BEGIN
            SELECT source_id INTO STRICT NEW.source_id
            FROM recovery_source WHERE singleton FOR SHARE;
            NEW.txid := pg_current_xact_id();
            NEW.exported_at := NULL;
            PERFORM pg_notify('findocs_deletions', '');
            RETURN NEW;
        END $$;
        REVOKE ALL ON FUNCTION findocs.assign_recovery_identity() FROM PUBLIC;
        CREATE TRIGGER deletion_journal_identity BEFORE INSERT ON findocs.deletion_journal
            FOR EACH ROW EXECUTE FUNCTION findocs.assign_recovery_identity();
    """)


def downgrade() -> None:
    op.execute("""
        DROP TRIGGER deletion_journal_identity ON findocs.deletion_journal;
        DROP FUNCTION findocs.assign_recovery_identity();
        ALTER TABLE findocs.deletion_journal DROP COLUMN source_id;
        DROP TABLE findocs.recovery_source;
    """)
