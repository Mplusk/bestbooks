"""Bring installations of both released 0016 variants to a common schema."""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade():
    columns = sa.inspect(op.get_bind()).get_columns("literature_campaigns")
    if all(c["name"] != "audit_id" for c in columns):
        op.add_column("literature_campaigns", sa.Column("audit_id", sa.String(36), nullable=True))


def downgrade():
    op.drop_column("literature_campaigns", "audit_id")
