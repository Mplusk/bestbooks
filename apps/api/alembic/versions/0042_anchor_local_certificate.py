"""Append-only local disclosure proof certificates."""

from alembic import op
import sqlalchemy as sa

revision = "0042_anchor_local_certificate"
down_revision = "0041_anchor_disclosure"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "anchor_disclosure_local_certificates",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("anchor_disclosure_tasks.id"), nullable=False, unique=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("anchor_id", sa.String(36), sa.ForeignKey("world_assertion_time_anchors.id"), nullable=False),
        sa.Column("source_canon_head_id", sa.String(36), sa.ForeignKey("literature_canon_commits.id"), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("certificate_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )
    for column in ("project_id", "scene_id", "anchor_id"):
        op.create_index("ix_anchor_disclosure_local_certificates_" + column,
                        "anchor_disclosure_local_certificates", [column])


def downgrade():
    op.drop_table("anchor_disclosure_local_certificates")
