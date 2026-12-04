"""Persist typed omission proposals without accepting them into canon."""
from alembic import op
import sqlalchemy as sa

revision = "0046_omission_proposals"
down_revision = "0045_archive_candidates"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("omission_proposals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("validation_id", sa.String(36), sa.ForeignKey("literature_validations.id"), nullable=False),
        sa.Column("snapshot_hash", sa.String(64), nullable=False),
        sa.Column("omission_hash", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("validation_id", "omission_hash", "version", name="uq_omission_proposal_version"))
    op.create_index("ix_omission_proposals_project_id", "omission_proposals", ["project_id"])


def downgrade():
    op.drop_table("omission_proposals")
