"""Record replay receipts and prevent re-export from cascaded chat deletions."""

from alembic import op

revision = "0016_recovery_replay"
down_revision = "0015_recovery_journal"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE findocs.replayed_events (
            source_id uuid NOT NULL, event_id bigint NOT NULL,
            digest text NOT NULL CHECK (length(digest)=64),
            applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY(source_id,event_id)
        );
        GRANT SELECT, INSERT ON findocs.replayed_events TO findocs_worker;
        CREATE FUNCTION findocs.skip_replay_export() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF session_user = 'findocs_worker'
               AND current_setting('findocs.replaying',true) = 'on' THEN
                RETURN NULL;
            END IF;
            RETURN NEW;
        END $$;
        REVOKE ALL ON FUNCTION findocs.skip_replay_export() FROM PUBLIC;
        CREATE TRIGGER before_replay_export BEFORE INSERT ON findocs.deletion_journal
            FOR EACH ROW EXECUTE FUNCTION findocs.skip_replay_export();
    """)


def downgrade():
    op.execute("""
        DROP TRIGGER before_replay_export ON findocs.deletion_journal;
        DROP FUNCTION findocs.skip_replay_export();
        DROP TABLE findocs.replayed_events;
    """)
