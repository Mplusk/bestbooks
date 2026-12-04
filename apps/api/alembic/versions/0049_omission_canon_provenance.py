"""Link an accepted omitted fact to its independent evidence."""
from alembic import op
import sqlalchemy as sa

revision = "0049_omission_canon"
down_revision = "0048_omission_review_proof"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("omission_canon_provenance",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False, index=True),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("commit_id", sa.String(36), sa.ForeignKey("literature_canon_commits.id"), nullable=False),
        sa.Column("proof_id", sa.String(36), sa.ForeignKey("omission_review_provenance.id"), nullable=False, unique=True),
        sa.Column("fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False, unique=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False))


def downgrade():
    op.drop_table("omission_canon_provenance")
