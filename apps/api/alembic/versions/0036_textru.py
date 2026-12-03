"""Private Text.ru originality checks and editorial decisions."""

from alembic import op
import sqlalchemy as sa

revision = "0036_textru"
down_revision = "0035_origin"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "text_ru_checks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "book_id",
            sa.String(36),
            sa.ForeignKey("literature_books.id"),
            nullable=False,
        ),
        sa.Column("created_at", sa.String(48), nullable=False),
        sa.Column("remote_id", sa.String(100)),
        sa.Column("report", sa.JSON, nullable=False),
    )
    op.create_index("ix_text_ru_checks_book_id", "text_ru_checks", ["book_id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM text_ru_checks LIMIT 1")).first():
        raise RuntimeError("Downgrade would discard originality reports")
    op.drop_table("text_ru_checks")
