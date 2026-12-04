"""Persist the database authentication mode."""

from alembic import op

revision = "0004_runtime_mode"
down_revision = "0003_alpha_runtime"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE findocs.runtime_mode (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            mode text NOT NULL CHECK (mode IN ('accounts', 'legacy_single_user')),
            owner_id uuid REFERENCES findocs.users(id),
            CHECK ((mode = 'legacy_single_user') = (owner_id IS NOT NULL))
        );
        INSERT INTO findocs.runtime_mode (mode) VALUES ('accounts');
        GRANT SELECT ON findocs.runtime_mode TO findocs_app, findocs_worker;
    """)


def downgrade():
    op.execute("DROP TABLE findocs.runtime_mode")
