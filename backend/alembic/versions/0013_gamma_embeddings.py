"""Gamma A8. Extend the original 0004 SQL schema without enabling a model."""

from pathlib import Path

from alembic import op

revision = "0013_gamma_embeddings"
down_revision = "0012_workspace_purge_attempts"
branch_labels = None
depends_on = None


def upgrade():
    database = Path(__file__).resolve().parents[3] / "database"
    with op.get_bind().connection.driver_connection.cursor() as cur:
        for name in ("0004_embeddings.sql", "0013_gamma_registry.sql"):
            cur.execute((database / name).read_text(encoding="utf-8"), prepare=False)
            cur.execute("SET ROLE findocs_owner")


def downgrade():
    op.execute("""
        UPDATE findocs.jobs SET status='cancelled', cancel_requested=true, lease_token=NULL,
            lease_until=NULL, locked_by=NULL, finished_at=clock_timestamp()
            WHERE kind='embed_backfill' AND status IN ('queued','running');
        DROP TRIGGER gamma_coverage ON findocs.documents;
        DROP FUNCTION findocs.check_run_coverage(), findocs.lock_registry(),
            findocs.transition_model(smallint,text), findocs.cleanup_retired(integer);
        DROP TABLE findocs.chunk_embeddings, findocs.embedding_models, findocs.embedding_registry;
        DROP FUNCTION findocs.trg_embeddings_valid();
    """)
