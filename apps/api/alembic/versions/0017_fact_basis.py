"""Preserve holder and optional source event on extracted knowledge claims."""

from alembic import op
import sqlalchemy as sa

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("literature_facts", sa.Column("holder", sa.String(length=300), nullable=True))
    op.add_column(
        "literature_facts", sa.Column("basis_event_id", sa.String(length=36), nullable=True)
    )


def downgrade():
    op.drop_column("literature_facts", "basis_event_id")
    op.drop_column("literature_facts", "holder")
