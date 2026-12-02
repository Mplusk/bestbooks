"""Keep the accepted fact membership on each canon commit."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.add_column(
        "literature_canon_commits",
        sa.Column("fact_ids", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade():
    op.drop_column("literature_canon_commits", "fact_ids")
