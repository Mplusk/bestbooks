"""Isolated delegated scene-local disclosure review tasks."""

from alembic import op
import sqlalchemy as sa

revision = "0041_anchor_disclosure"
down_revision = "0040_independent_audits"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "anchor_disclosure_tasks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("anchor_id", sa.String(36), sa.ForeignKey("world_assertion_time_anchors.id"), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("snapshot_hash", sa.String(64), nullable=False),
        sa.Column("first_result", sa.JSON(), nullable=True),
        sa.Column("second_result", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("lease", sa.Integer(), nullable=False),
        sa.Column("fence", sa.Integer(), nullable=False),
        sa.Column("due", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.UniqueConstraint("project_id", "request_key"),
    )
    for column in ("project_id", "scene_id", "status"):
        op.create_index("ix_anchor_disclosure_tasks_" + column, "anchor_disclosure_tasks", [column])


def downgrade():
    op.drop_table("anchor_disclosure_tasks")
