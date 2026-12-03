"""Queue accepted-scene checks after committed world or canon changes."""

from alembic import op
import sqlalchemy as sa

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("canon_revalidations") as batch:
        batch.alter_column("change_id", existing_type=sa.String(36), nullable=True)
        batch.add_column(sa.Column("trigger_id", sa.String(100), nullable=True))
        batch.add_column(sa.Column("trigger_kind", sa.String(40), nullable=True))
        batch.create_unique_constraint("uq_revalidation_trigger_scene", ["trigger_id", "scene_id"])
        batch.create_check_constraint(
            "ck_revalidation_origin",
            "(change_id IS NOT NULL AND trigger_id IS NULL AND trigger_kind IS NULL) OR "
            "(change_id IS NULL AND trigger_id IS NOT NULL AND trigger_kind IS NOT NULL)",
        )


def downgrade():
    if op.get_bind().execute(sa.text(
        "SELECT 1 FROM canon_revalidations WHERE trigger_id IS NOT NULL LIMIT 1"
    )).first():
        raise RuntimeError("Cannot discard snapshot revalidations on downgrade")
    with op.batch_alter_table("canon_revalidations") as batch:
        batch.drop_constraint("ck_revalidation_origin", type_="check")
        batch.drop_constraint("uq_revalidation_trigger_scene", type_="unique")
        batch.drop_column("trigger_kind")
        batch.drop_column("trigger_id")
        batch.alter_column("change_id", existing_type=sa.String(36), nullable=False)
