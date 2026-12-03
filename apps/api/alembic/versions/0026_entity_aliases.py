"""Explicit author-approved aliases for world entities."""

from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "world_entities",
        sa.Column("aliases", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade():
    op.drop_column("world_entities", "aliases")
