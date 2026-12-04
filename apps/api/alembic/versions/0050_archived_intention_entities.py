"""Preserve local object and recipient links for restored intention history."""
from alembic import op
import sqlalchemy as sa

revision = "0050_archived_intention"
down_revision = "0049_omission_canon"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("archived_omission_proposals", sa.Column("object_entity_id", sa.String(36), nullable=True))
    op.add_column("archived_omission_proposals", sa.Column("recipient_entity_id", sa.String(36), nullable=True))
    op.create_foreign_key("fk_archived_intention_object", "archived_omission_proposals", "world_entities", ["object_entity_id"], ["id"])
    op.create_foreign_key("fk_archived_intention_recipient", "archived_omission_proposals", "world_entities", ["recipient_entity_id"], ["id"])


def downgrade():
    op.drop_constraint("fk_archived_intention_recipient", "archived_omission_proposals", type_="foreignkey")
    op.drop_constraint("fk_archived_intention_object", "archived_omission_proposals", type_="foreignkey")
    op.drop_column("archived_omission_proposals", "recipient_entity_id")
    op.drop_column("archived_omission_proposals", "object_entity_id")
