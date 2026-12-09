"""Join existing Beta and Alpha retention migration histories."""

revision = "0010_beta_alpha_merge"
down_revision = ("0009_deleted_memberships", "0005_alpha_retention")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
