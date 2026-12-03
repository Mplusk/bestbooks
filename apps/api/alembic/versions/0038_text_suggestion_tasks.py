"""Durable, independently reviewed suggestions."""
from alembic import op
import sqlalchemy as sa

revision = "0038_text_suggestion_tasks"
down_revision = "0037_gigachat_scope"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "text_suggestion_tasks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("request_key", sa.String(128), nullable=False, unique=True),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("generated", sa.JSON(), nullable=True),
        sa.Column("reviewed", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("due", sa.Integer(), nullable=False),
        sa.Column("lease", sa.Integer(), nullable=False),
        sa.Column("fence", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("text_suggestion_tasks")
