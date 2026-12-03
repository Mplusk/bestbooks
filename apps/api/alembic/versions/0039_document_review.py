"""Track origin and independent review of generated planning documents."""
from alembic import op
import sqlalchemy as sa

revision = "0039_document_review"
down_revision = "0038_text_suggestion_tasks"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("literature_planning_documents", sa.Column("origin", sa.String(16), nullable=False, server_default="unknown"))
    op.add_column("literature_planning_documents", sa.Column("review_evidence", sa.JSON(), nullable=True))

def downgrade():
    op.drop_column("literature_planning_documents", "review_evidence")
    op.drop_column("literature_planning_documents", "origin")
