"""One explicitly requested continuation of a scene-local proof."""

from alembic import op
import sqlalchemy as sa

revision = "0043_anchor_continuation"
down_revision = "0042_anchor_local_certificate"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "anchor_disclosure_continuations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("source_task_id", sa.String(36), sa.ForeignKey("anchor_disclosure_tasks.id"), nullable=False, unique=True),
        sa.Column("child_task_id", sa.String(36), sa.ForeignKey("anchor_disclosure_tasks.id"), nullable=False, unique=True),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("output_limit", sa.Integer(), nullable=False),
        sa.Column("operator", sa.String(24), nullable=False),
        sa.Column("source_snapshot_hash", sa.String(64), nullable=False),
        sa.Column("first_result_hash", sa.String(64), nullable=False),
        sa.Column("source_terminal_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.UniqueConstraint("project_id", "request_key"),
    )


def downgrade():
    op.drop_table("anchor_disclosure_continuations")
