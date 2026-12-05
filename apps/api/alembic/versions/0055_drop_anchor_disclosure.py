"""Drop deprecated anchor_disclosure tables."""
from alembic import op

revision = "0055_drop_anchor_disclosure"
down_revision = "0054_restored_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("anchor_disclosure_local_certificates")
    op.drop_table("anchor_disclosure_continuations")
    op.drop_table("anchor_disclosure_tasks")


def downgrade():
    raise NotImplementedError("anchor_disclosure tables were removed in Stage 1 refactoring")
