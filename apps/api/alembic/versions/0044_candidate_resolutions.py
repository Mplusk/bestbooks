"""Append-only author proposals for candidates of an accepted scene."""

from alembic import op
import sqlalchemy as sa

revision = "0044_candidate_resolutions"
down_revision = "0043_anchor_continuation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "accepted_candidate_resolutions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
        sa.Column("fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("supersedes_id", sa.String(36), sa.ForeignKey("accepted_candidate_resolutions.id"), nullable=True),
        sa.Column("operator", sa.String(24), nullable=False),
        sa.Column("disposition", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("snapshot_hash", sa.String(64), nullable=False),
        sa.Column("record_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "scene_id", "run_id", "fact_id", "version", name="uq_candidate_resolution_version"),
    )
    for field in ("project_id", "scene_id", "revision_id", "run_id", "fact_id"):
        op.create_index("ix_accepted_candidate_resolutions_" + field, "accepted_candidate_resolutions", [field])


def downgrade():
    op.drop_table("accepted_candidate_resolutions")
