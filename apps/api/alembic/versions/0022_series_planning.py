"""Allow editorial development before a series has its first scene."""

from alembic import op
import sqlalchemy as sa

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("editorial_runs") as table:
        table.alter_column("scene_id", existing_type=sa.String(36), nullable=True)


def downgrade():
    if (
        op.get_bind()
        .execute(sa.text("SELECT 1 FROM editorial_runs WHERE scene_id IS NULL LIMIT 1"))
        .first()
    ):
        raise RuntimeError(
            "Rollback requires restoring the pre-release backup to preserve series planning runs"
        )
    with op.batch_alter_table("editorial_runs") as table:
        table.alter_column("scene_id", existing_type=sa.String(36), nullable=False)
