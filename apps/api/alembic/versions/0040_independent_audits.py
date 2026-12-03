"""Preserve independent audit phases and their immutable evidence."""
from alembic import op
import sqlalchemy as sa

revision = "0040_independent_audits"
down_revision = "0039_document_review"
branch_labels = None
depends_on = None

def upgrade():
    for table in ("literature_book_audits", "literature_chapter_audits"):
        op.add_column(table, sa.Column("audit_phase", sa.String(16), nullable=False, server_default="primary"))
        op.add_column(table, sa.Column("verification_binding", sa.JSON(), nullable=True))
        op.add_column(table, sa.Column("primary_report", sa.JSON(), nullable=True))
        op.add_column(table, sa.Column("primary_status", sa.String(32), nullable=True))
        op.add_column(table, sa.Column("primary_error", sa.String(500), nullable=True))
        op.add_column(table, sa.Column("verification_report", sa.JSON(), nullable=True))
        op.add_column(table, sa.Column("verification_status", sa.String(32), nullable=True))
        op.add_column(table, sa.Column("archived_original", sa.JSON(), nullable=True))

def downgrade():
    for table in ("literature_chapter_audits", "literature_book_audits"):
        for column in ("archived_original", "verification_status", "verification_report", "primary_error", "primary_status", "primary_report", "verification_binding", "audit_phase"):
            op.drop_column(table, column)
