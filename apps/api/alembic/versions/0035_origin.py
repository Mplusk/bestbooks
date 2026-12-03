"""Retain local diagnostics by book and revision."""

from alembic import op
import sqlalchemy as sa

revision = "0035_origin"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "literary_diagnostics",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "book_id",
            sa.String(36),
            sa.ForeignKey("literature_books.id"),
            nullable=False,
        ),
        sa.Column("checked_at", sa.String(48), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_literary_diagnostics_book_id", "literary_diagnostics", ["book_id"]
    )
    op.create_table(
        "external_origin_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "book_id",
            sa.String(36),
            sa.ForeignKey("literature_books.id"),
            nullable=False,
        ),
        sa.Column("checked_at", sa.String(48), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_external_origin_reviews_book_id", "external_origin_reviews", ["book_id"]
    )


def downgrade():
    if (
        op.get_bind()
        .execute(sa.text("SELECT 1 FROM literary_diagnostics LIMIT 1"))
        .first()
    ):
        raise RuntimeError("Downgrade would discard saved diagnostics")
    if (
        op.get_bind()
        .execute(sa.text("SELECT 1 FROM external_origin_reviews LIMIT 1"))
        .first()
    ):
        raise RuntimeError("Downgrade would discard external reviews")
    op.drop_table("external_origin_reviews")
    op.drop_table("literary_diagnostics")
