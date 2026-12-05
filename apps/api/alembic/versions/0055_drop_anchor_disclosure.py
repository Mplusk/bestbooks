"""Add storage for disclosure history restored from project archives."""

import sqlalchemy as sa
from alembic import op

revision = "0055_drop_anchor_disclosure"
down_revision = "0054_restored_evidence"
branch_labels = None
depends_on = None

ARCHIVE_TABLE = "anchor_disclosure_archive"


def upgrade():
    op.create_table(
        ARCHIVE_TABLE,
        sa.Column("seq", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("source_table", sa.String(64), nullable=False, index=True),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("archived_at", sa.Integer, nullable=False),
        sa.Column("imported", sa.Boolean, nullable=False, server_default=sa.false()),
    )


def downgrade():
    bind = op.get_bind()
    archive = sa.table(ARCHIVE_TABLE, sa.column("seq", sa.Integer))
    if bind.execute(sa.select(archive.c.seq).limit(1)).first():
        raise RuntimeError("Cannot downgrade with archived anchor disclosure history")
    op.drop_table(ARCHIVE_TABLE)
