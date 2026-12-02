"""Fence pre-archive work across a subsequent reopen."""

from alembic import op
import sqlalchemy as sa

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "literature_projects",
        sa.Column("editorial_epoch", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade():
    op.drop_column("literature_projects", "editorial_epoch")
