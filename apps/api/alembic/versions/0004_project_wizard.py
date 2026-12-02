"""Store the author's project settings for existing and future projects."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.add_column(
        "literature_projects",
        sa.Column("wizard_config", sa.JSON(), nullable=False, server_default="{}"),
    )


def downgrade():
    op.drop_column("literature_projects", "wizard_config")
