"""Pinned historical book originals and author recognitions."""

from alembic import op
import sqlalchemy as sa

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "historical_book_sources",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False
        ),
        sa.Column("book_id", sa.String(36), sa.ForeignKey("literature_books.id"), nullable=False),
        sa.Column(
            "source_file_id", sa.String(36), sa.ForeignKey("file_objects.id"), nullable=False
        ),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )
    op.create_index(
        "ix_historical_book_sources_project_id", "historical_book_sources", ["project_id"]
    )
    op.create_index("ix_historical_book_sources_book_id", "historical_book_sources", ["book_id"])


def downgrade():
    op.drop_table("historical_book_sources")
