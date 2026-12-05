"""Connect exact omission sources to their correction checks."""
from alembic import op
import sqlalchemy as sa

revision = "0053_issue_runs"
down_revision = "0052_issue_registry"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("issue_runs", sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("issue_id", sa.String(64), sa.ForeignKey("issue_records.id"), nullable=False),
                    sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
                    sa.UniqueConstraint("issue_id", "run_id"))
    op.create_index("ix_issue_runs_issue_id", "issue_runs", ["issue_id"])
    op.create_index("ix_issue_runs_run_id", "issue_runs", ["run_id"])


def downgrade():
    op.drop_index("ix_issue_runs_run_id", table_name="issue_runs")
    op.drop_index("ix_issue_runs_issue_id", table_name="issue_runs")
    op.drop_table("issue_runs")
