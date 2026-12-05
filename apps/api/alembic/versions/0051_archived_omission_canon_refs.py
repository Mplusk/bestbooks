"""Preserve local references for original canonical omission evidence."""
from alembic import op
import sqlalchemy as sa

revision = "0051_archived_canon_refs"
down_revision = "0050_archived_intention"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("archived_omission_proposals", sa.Column("canonical_refs", sa.JSON(), nullable=False, server_default="[]"))

def downgrade():
    op.drop_column("archived_omission_proposals", "canonical_refs")
