"""Keep imported evidence isolated from active jobs and canon."""
from alembic import op
import sqlalchemy as sa

revision = "0054_restored_evidence"
down_revision = "0053_issue_runs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("restored_evidence",
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False))


def downgrade():
    op.drop_table("restored_evidence")
