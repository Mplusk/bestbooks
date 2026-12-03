"""Keep publication evidence local to its checked release."""

from alembic import op
import sqlalchemy as sa

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "publication_evidence",
        sa.Column("release_id", sa.String(36), sa.ForeignKey("literature_book_releases.id"), primary_key=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM publication_evidence LIMIT 1")).first():
        raise RuntimeError("Downgrade would discard publication evidence")
    op.drop_table("publication_evidence")
