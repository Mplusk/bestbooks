"""Keep imported candidate declarations as unverified, read-only history."""
from alembic import op
import sqlalchemy as sa

revision = "0045_archive_candidates"
down_revision = "0044_candidate_resolutions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("archived_candidate_resolutions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("original", sa.JSON(), nullable=False))
    for field in ("project_id", "scene_id", "revision_id", "fact_id"):
        op.create_index("ix_archived_candidate_resolutions_" + field, "archived_candidate_resolutions", [field])


def downgrade():
    op.drop_table("archived_candidate_resolutions")
