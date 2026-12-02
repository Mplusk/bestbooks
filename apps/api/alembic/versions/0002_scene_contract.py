"""Bind a scene to a particular approved revision of its plan."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    with op.batch_alter_table("world_scene_scopes") as batch:
        batch.add_column(sa.Column("plan_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_scene_contract_document", "literature_planning_documents", ["plan_id"], ["id"]
        )


def downgrade():
    with op.batch_alter_table("world_scene_scopes") as batch:
        batch.drop_constraint("fk_scene_contract_document", type_="foreignkey")
        batch.drop_column("plan_id")
