"""Persist reviewed omission evidence separately from canonical facts."""
from alembic import op
import sqlalchemy as sa

revision = "0048_omission_review_proof"
down_revision = "0047_archived_omissions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("omission_review_provenance",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("proposal_id", sa.String(36), sa.ForeignKey("omission_proposals.id"), nullable=False),
        sa.Column("review_report_id", sa.String(36), sa.ForeignKey("literature_validations.id"), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("proposal_id", "review_report_id", name="uq_omission_review_proof"))
    op.create_index("ix_omission_review_provenance_project_id", "omission_review_provenance", ["project_id"])


def downgrade():
    op.drop_table("omission_review_provenance")
