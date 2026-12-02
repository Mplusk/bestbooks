"""Optional named story clocks and interval constraints."""

from alembic import op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        for table in ("world_events", "world_scene_scopes"):
            op.alter_column(table, "at", existing_type=sa.Integer(), type_=sa.BigInteger())
    op.add_column("world_events", sa.Column("timing", sa.JSON(), nullable=True))
    op.add_column("world_scene_scopes", sa.Column("calendar_id", sa.String(80), nullable=True))


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        for table in ("world_events", "world_scene_scopes"):
            op.alter_column(table, "at", existing_type=sa.BigInteger(), type_=sa.Integer())
    op.drop_column("world_scene_scopes", "calendar_id")
    op.drop_column("world_events", "timing")
