"""Retain imported omission proposals as non-active history."""
from alembic import op
import sqlalchemy as sa

revision = "0047_archived_omissions"
down_revision = "0046_omission_proposals"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("archived_omission_proposals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("validation_id", sa.String(36), sa.ForeignKey("literature_validations.id"), nullable=False),
        sa.Column("entity_id", sa.String(36), sa.ForeignKey("world_entities.id"), nullable=False),
        sa.Column("original", sa.JSON(), nullable=False))
    for field in ("project_id", "scene_id", "revision_id", "validation_id", "entity_id"):
        op.create_index("ix_archived_omission_proposals_" + field, "archived_omission_proposals", [field])


def downgrade():
    op.drop_table("archived_omission_proposals")
