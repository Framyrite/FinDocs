"""Fence GC pause owners.

Revision ID: 0014_gc_barrier
Revises: 0013_gamma_embeddings
"""

from alembic import op

revision = "0014_gc_barrier"
down_revision = "0013_gamma_embeddings"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE SEQUENCE findocs.gc_pause_fence_seq")
    op.execute(
        "ALTER TABLE findocs.maintenance_flags ADD COLUMN owner uuid, ADD COLUMN fence bigint"
    )
    op.execute("GRANT USAGE, SELECT ON SEQUENCE findocs.gc_pause_fence_seq TO findocs_worker")


def downgrade():
    op.execute("ALTER TABLE findocs.maintenance_flags DROP COLUMN fence, DROP COLUMN owner")
    op.execute("DROP SEQUENCE findocs.gc_pause_fence_seq")
